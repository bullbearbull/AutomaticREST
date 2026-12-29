"""보내기 — 저장한 조각을 데이터베이스 서버로 보낸다. 같은 조각은 언제 보내도 내용이 같다.

보낼 조각은 저장소에 그대로 있으므로 따로 쌓아 두지 않는다. 서버가 꺼져 있으면 보내지 못한 채로
남고, 다음에 보낼 때 받은 차례대로 다시 나간다.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, field
from typing import Any

from automaticrest import __version__
from automaticrest.audit import Anchor, AuditLog
from automaticrest.collect.client import (
    INVALID_RESPONSE,
    ApiError,
    CollectError,
    decode_json_object,
)
from automaticrest.connections import DATABASE, ConnectionStore, get_connection
from automaticrest.datasets import Dataset
from automaticrest.descriptions import DESCRIPTIONS, ColumnDescription, DatasetDescription
from automaticrest.keys import KeyStore
from automaticrest.load import EMPTY, PENDING, WAITING, Answer, DataStore, SavedPiece
from automaticrest.outbound import Outbound

#: 묶음의 모양을 정한 형식의 번호.
FORMAT_VERSION = "1"
#: 서버에 알리는 이 프로그램의 이름.
SERVICE = "rest"
#: 조각을 받는 자리.
PIECES_PATH = "/v1/batches/pieces"
#: 데이터셋의 이름과 뜻을 받는 자리. 없는 서버도 있다.
DESCRIPTIONS_PATH = "/v1/batches/datasets"
#: 한 요청에 담는 조각의 수와, 압축하지 않은 행의 크기. 조각 하나가 더 크면 혼자 보낸다.
MAX_PIECES = 100
MAX_ROW_BYTES = 20 * 1024 * 1024
#: 서버가 한 번에 받는 크기(압축한 것).
MAX_BODY_BYTES = 50 * 1024 * 1024
#: 서버는 받은 행을 모두 넣은 뒤에 답한다. 그때까지 기다리는 시간(초).
TIMEOUT = 600.0
#: 모으는 동안에는 이만큼만 기다린다(초). 답을 받지 못했으면 나중에 같은 것을 다시 보낸다.
LIVE_TIMEOUT = 60.0
#: 모으는 동안 이만큼 지날 때마다 보낸다(초). 조각마다 보내면 토큰의 하루 횟수가 모자란다.
SEND_EVERY = 10.0
#: 보내지 못했을 때 다시 해 보기 전에 쉬는 시간(초). 거듭 실패하면 두 배씩, 끝의 값까지 늘린다.
FIRST_PAUSE = 60.0
LONGEST_PAUSE = 600.0
#: 사람의 확인을 기다리는 데이터셋에 다시 물어보기 전에 쉬는 시간(초). 물을 때마다 두 배씩, 끝의
#: 값까지 늘린다.
FIRST_ASK = 30.0
LONGEST_ASK = 300.0
#: 켜 두었을 때 데이터셋이 많아도 이만큼은 띄어서 물어본다(초). 하루에 2,880번을 넘지 않는다.
ASK_APART = 30.0
#: 켜 두었을 때 보낼 것이 없으면 이만큼 지난 뒤에 저장소를 다시 본다(초).
LOOK_EVERY = 30.0

#: 끝난 조각의 답 — 넣음, 사람이 되돌림, 사람이 받지 않기로 함. 보낼 것이 없던 조각도 끝난 것으로
#: 본다.
_FINISHED = ("loaded", "rolled_back", "refused")
DONE = (*_FINISHED, EMPTY)
#: 번호는 같은데 내용이 다르다는 답과, 너무 커서 보내지 않은 조각. 다시 보내지 않는다.
CONFLICT = "conflict"
TOO_LARGE = "too_large"
PROBLEMS = (CONFLICT, TOO_LARGE)
#: `conflict`라는 답이 조각의 번호를 가리킬 때의 자리. 다른 자리이면 서버에서 고치고 다시 보낸다.
_PIECE_NUMBER = "source.piece_no"

#: 사람의 확인을 기다리는 까닭.
_REASONS = {
    "new_table": "처음 보낸 자료라 표의 모양을 정해야 합니다",
    "new_columns": "처음 보는 컬럼이 있어 표의 모양을 다시 정해야 합니다",
    "missing_required": "비면 안 되는 컬럼이 없습니다",
    "table_not_available": "숨긴 표입니다",
    "mode_changed": "넣는 방법이 확인한 것과 달라 표의 모양을 다시 정해야 합니다",
    "keys_changed": "묶음을 가르는 열쇠가 확인한 것과 달라 표의 모양을 다시 정해야 합니다",
    "numbers_found": "주민등록번호나 카드번호처럼 보이는 값이 있습니다",
    "too_many_wrong": "틀린 행이 많습니다",
    "too_many_superseded": "키가 같고 값이 다른 행이 많습니다",
    "too_many_deleted": "지워지는 행이 많습니다",
    "missing_columns": "앞에 넣은 값이 있는 컬럼이 없습니다",
    "wrong_and_deleted": "틀린 행과 지워지는 행이 함께 있습니다",
    "group_split": "같은 수집의 다른 조각이 보낸 묶음의 행이 지워집니다",
}
_HINTS = {
    401: "토큰은 automaticrest key set db 명령으로 넣습니다.",
    404: "이 주소의 서버가 조각을 받을 수 있는지, 주소와 서버의 판을 확인하세요.",
}
_TOO_LARGE_STATUS = 413
#: 서버가 요청을 받았다는 상태. 조각마다의 결과는 답에 있다.
ANSWERED = 200
#: 이 주소로는 받지 않는다는 상태.
_NO_SUCH_PLACE = (404, 405)
_NOT_ASCII = re.compile(r"[^\x00-\x7f]")
_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
#: 표와 열의 이름이 될 수 있는 길이.
_NAME_LENGTH = 63
#: 조각의 조건과, 데이터의 출처와 이용 조건을 적을 수 있는 길이.
_SLICE_LENGTH = 500
_NOTES_LENGTH = 500


@dataclass(frozen=True)
class Sent:
    """보낸 결과. `done`은 서버가 받은 조각의 수, `left_out`은 서버가 틀렸다고 뺀 행의 수다.

    `waiting`에 글이 있으면 서버에서 사람이 그 데이터셋을 확인할 때까지 기다려야 한다. `problems`는
    다시 보내지 않고 남겨 둔 조각이고, `notes`는 서버가 알려 온 말이다.
    """

    dataset: str
    done: int = 0
    left_out: int = 0
    waiting: str = ""
    problems: list[Answer] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def __add__(self, other: Sent) -> Sent:
        """같은 데이터셋의 두 결과를 더한다."""
        return Sent(
            self.dataset,
            self.done + other.done,
            self.left_out + other.left_out,
            self.waiting or other.waiting,
            [*self.problems, *other.problems],
            list(dict.fromkeys([*self.notes, *other.notes])),
        )


@dataclass(frozen=True)
class _Packed:
    """요청에 담을 조각 하나 — 행을 한 줄에 하나씩 적은 JSON과, 조회 조건을 적은 글."""

    piece: SavedPiece
    slice: str
    lines: bytes


@dataclass(frozen=True)
class _Reply:
    """서버의 답 — 읽은 것까지의 조각마다의 답과, 뺀 행의 수, 알려 온 말, 처음 만난 오류."""

    answers: list[Answer]
    left_out: int
    notes: list[str]
    trouble: ApiError | None


class PieceSender:
    """데이터셋 하나의 조각을 보낸다."""

    def __init__(
        self,
        dataset: Dataset,
        *,
        store: DataStore | None = None,
        keys: KeyStore | None = None,
        audit: AuditLog | None = None,
        connections: ConnectionStore | None = None,
    ) -> None:
        """보낼 데이터셋과 저장소, 토큰을 찾을 곳, 감사 로그, 연결의 상태를 읽을 곳을 받는다."""
        self._dataset = dataset
        self._store = DataStore() if store is None else store
        self._keys = KeyStore() if keys is None else keys
        self._audit = AuditLog() if audit is None else audit
        self._connections = ConnectionStore() if connections is None else connections
        self._most = MAX_PIECES
        self._careful = True
        self._described = False

    def send(self, timeout: float = TIMEOUT) -> Sent | None:
        """요청 하나에 담을 만큼 보낸다. 보낼 조각이 없으면 `None`이다.

        서버에 연결하지 못하거나 서버가 받지 않은 조각이 있으면 오류를 낸다. 그 조각은 보내지 않은
        것으로 남는다. 서버가 이미 넣었는데 답을 받지 못한 것이어도, 다시 보내면 같은 답이 온다.
        """
        token = self._keys.require(DATABASE)
        packed, empty = self._pack()
        if empty:
            self._store.settle(empty)
        if not packed:
            return Sent(self._dataset.name) if empty else None
        body = self._body(packed)
        if len(body) > MAX_BODY_BYTES:
            return self._shrink(packed)
        out = Outbound(DATABASE, store=self._connections, audit=self._audit)
        is_new = self._careful and self._store.is_unconfirmed(self._dataset)
        notes = self._describe(out, token, timeout) if is_new else []
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-ndjson",
            "Content-Encoding": "gzip",
        }
        status, content = out.post(PIECES_PATH, body, timeout, headers)
        if status == _TOO_LARGE_STATUS:
            return self._shrink(packed)
        reply = _read_reply(status, content, [each.piece for each in packed])
        self._store.settle(reply.answers)
        waiting = [answer for answer in reply.answers if answer.status == WAITING]
        if waiting and not is_new:
            # 확인한 뒤에 새 칸이 왔다. 늦게 알려도 화면에는 나온다. 여기에서 알리지 못하면 다음에
            # 물어볼 때 알리므로, 보낸 결과를 버리지 않는다.
            with suppress(CollectError):
                notes = self._describe(out, token, timeout)
        self._careful = bool(waiting) or reply.trouble is not None
        if reply.trouble is not None:
            raise reply.trouble
        return Sent(
            self._dataset.name,
            sum(answer.status in DONE for answer in reply.answers),
            reply.left_out,
            waiting[0].message or "까닭을 알 수 없음" if waiting else "",
            [answer for answer in reply.answers if answer.status in PROBLEMS],
            [*notes, *reply.notes],
        )

    def _describe(self, out: Outbound, token: str, timeout: float) -> list[str]:
        """데이터셋의 이름과 뜻을 알린다. 서버가 받지 않아도 데이터는 보내므로, 까닭만 돌려준다.

        받았다는 답을 들으면 다시 알리지 않는다. 받을 자리가 없는 서버이면 아무 말도 하지 않는다.
        """
        described = DESCRIPTIONS.get(self._dataset.name)
        if described is None or self._described:
            return []
        body = json.dumps(_description(self._dataset, described), ensure_ascii=False)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        status, content = out.post(DESCRIPTIONS_PATH, body.encode("utf-8"), timeout, headers)
        reply = decode_json_object(content)
        self._described = status == ANSWERED and reply is not None and reply.get("ok") is True
        if self._described or status in _NO_SUCH_PLACE:
            return []
        return [f"{self._dataset.name}의 이름과 뜻은 받지 않았습니다. {_refusal(status, reply)}"]

    def send_all(self) -> Iterator[Sent]:
        """남은 조각이 없거나 확인을 기다려야 할 때까지 보내며, 요청마다 결과를 돌려준다."""
        while (sent := self.send()) is not None:
            yield sent
            if sent.waiting:
                return

    def _pack(self) -> tuple[list[_Packed], list[Answer]]:
        """요청 하나에 담을 조각과, 보낼 행이 없어 끝난 것으로 적을 조각을 고른다.

        조건이 같은 조각은 같은 행을 담고 있다. 앞의 조각이 확인을 기다리는데 뒤의 것이 먼저
        들어가지 않도록 한 요청에 담지 않는다. 묶음으로 바꾸는 데이터셋은 조각마다 묶음의 행을
        모두 보내, 뒤의 것이 먼저 들어가도 끝이 같으므로 함께 담는다.
        """
        packed: list[_Packed] = []
        empty: list[Answer] = []
        slices: set[str] = set()
        size = 0
        unsent = self._store.unsent(self._dataset, self._most, careful=self._careful)
        with closing(unsent) as pieces:
            for piece in pieces:
                if not piece.rows:
                    empty.append(Answer(piece.run_id, piece.piece_no, EMPTY))
                    continue
                found = _slice(piece.conditions)
                lines = _row_lines(piece)
                size += len(lines)
                if packed and (size > MAX_ROW_BYTES or found in slices):
                    break
                if self._dataset.unique:
                    slices.add(found)
                packed.append(_Packed(piece, found, lines))
        return packed, empty

    def _body(self, packed: Sequence[_Packed]) -> bytes:
        """조각마다 묶음 한 줄과 행 줄들을 잇고 압축한다. 감사 로그의 끝은 바로 전에 읽는다."""
        anchor = self._audit.anchor()
        parts = []
        for each in packed:
            parts += [_json_line(_bundle(self._dataset, each, anchor)), each.lines]
        return gzip.compress(b"".join(parts), compresslevel=6, mtime=0)

    def _shrink(self, packed: Sequence[_Packed]) -> Sent:
        """요청이 너무 컸으면 다음에는 조각을 덜 담는다. 조각 하나도 크면 보내지 않고 남긴다."""
        self._most = max(1, len(packed) // 2)
        if len(packed) > 1:
            return Sent(self._dataset.name)
        piece = packed[0].piece
        text = "한 번에 보낼 수 있는 크기보다 큽니다. 조건을 좁혀 다시 모으세요."
        answer = Answer(piece.run_id, piece.piece_no, TOO_LARGE, message=text)
        self._store.settle([answer])
        return Sent(self._dataset.name, problems=[answer])


class LiveSending:
    """모으는 동안 조각을 이어서 보낸다. 보내지 못해도 수집은 멈추지 않고, 까닭만 알린다."""

    def __init__(
        self,
        sender: PieceSender,
        dataset: Dataset,
        *,
        store: DataStore,
        connections: ConnectionStore | None = None,
        on_send: Callable[[Sent | CollectError], None] | None = None,
    ) -> None:
        """보내는 쪽과, 보낸 결과나 보내지 못한 까닭을 받을 함수를 받는다."""
        self._sender = sender
        self._dataset = dataset
        self._store = store
        self._connections = ConnectionStore() if connections is None else connections
        self._on_send = on_send
        self._next = 0.0
        self._pause = _Pause(FIRST_PAUSE, LONGEST_PAUSE)
        self._ask = _Pause(FIRST_ASK, LONGEST_ASK)

    def piece_saved(self) -> None:
        """조각을 하나 저장했을 때 부른다. 보낸 지 얼마 되지 않았으면 다음에 모아서 보낸다."""
        if time.monotonic() >= self._next:
            self._try(finishing=False)

    def finish(self) -> None:
        """수집이 끝났을 때 부른다. 남은 조각을 모두 보낸다."""
        self._try(finishing=True)

    def _try(self, *, finishing: bool) -> None:
        """연결이 켜져 있으면 보낸다. 다른 곳에서 같은 데이터셋을 보내고 있으면 그쪽에 맡긴다."""
        if not self._connections.is_enabled(DATABASE):
            return
        try:
            with self._store.sending(self._dataset, 30.0 if finishing else 0.0) as mine:
                if not mine:
                    return
                waiting = self._send_all() if finishing else self._send_once()
        except (CollectError, OSError) as exc:
            self._report(_as_collect_error(exc))
            self._next = time.monotonic() + self._pause.longer()
        else:
            self._pause.reset()
            if not waiting:
                self._ask.reset()
            self._next = time.monotonic() + (self._ask.longer() if waiting else SEND_EVERY)

    def _send_all(self) -> bool:
        """남은 조각을 모두 보낸다. 서버에서 확인을 기다려야 하면 참이다."""
        waiting = False
        for sent in self._sender.send_all():
            self._report(sent)
            waiting = bool(sent.waiting)
        return waiting

    def _send_once(self) -> bool:
        """요청 하나만 보낸다. 서버에서 확인을 기다려야 하면 참이다."""
        sent = self._sender.send(LIVE_TIMEOUT)
        if sent is not None:
            self._report(sent)
        return sent is not None and bool(sent.waiting)

    def _report(self, found: Sent | CollectError) -> None:
        """보낸 결과나 보내지 못한 까닭을 알린다."""
        if self._on_send is not None:
            self._on_send(found)


class StandingSending:
    """켜 둔 동안 저장소를 보며 남은 조각을 보낸다. 새로 모은 것도, 앞에서 보내지 못한 것도 간다.

    사람의 확인을 기다리는 데이터셋은 맨 앞의 조각 하나로 가끔 다시 물어보고, 확인되면 나머지를
    이어서 보낸다. 보낼 것이 없으면 요청도 보내지 않는다.
    """

    def __init__(
        self,
        datasets: Mapping[str, Dataset],
        *,
        store: DataStore | None = None,
        keys: KeyStore | None = None,
        audit: AuditLog | None = None,
        connections: ConnectionStore | None = None,
        on_send: Callable[[Sent | CollectError], None] | None = None,
    ) -> None:
        """보낼 데이터셋을 이름마다 받는다.

        `on_send`는 보낸 결과나 보내지 못한 까닭을 받는다. 다시 물어본 답이나 까닭이 앞과 같으면
        되풀이해 부르지 않는다.
        """
        self._datasets = datasets
        self._store = DataStore() if store is None else store
        self._keys = KeyStore() if keys is None else keys
        self._audit = AuditLog() if audit is None else audit
        self._connections = ConnectionStore() if connections is None else connections
        self._on_send = on_send
        self._turns: dict[str, _Turn] = {}
        self._told: dict[str, str] = {}
        self._next_ask = 0.0
        self._pause = _Pause(FIRST_PAUSE, LONGEST_PAUSE)

    def step(self) -> float:
        """보낼 때가 된 데이터셋마다 요청을 하나씩 보내고, 다음에 부를 때까지 쉴 시간(초)을 준다.

        서버에 연결하지 못했거나 토큰이 맞지 않으면 모두 함께 쉰다. 쉬는 시간은 거듭 실패할 때마다
        늘어난다.
        """
        try:
            if not self._connections.is_enabled(DATABASE):
                return LOOK_EVERY
            sent_more = self._round()
        except (CollectError, OSError) as exc:
            self._report("", _as_collect_error(exc))
            return self._pause.longer()
        self._pause.reset()
        self._told.pop("", None)
        return 0.0 if sent_more else LOOK_EVERY

    def _round(self) -> bool:
        """데이터셋을 차례가 오래된 것부터 한 번씩 돌며 보낸다. 곧바로 더 보낼 수 있으면 참이다.

        확인을 기다리는 데이터셋은 그 가운데 차례가 가장 오래된 하나에만 물어본다.
        """
        ready: list[_Turn] = []
        waiting: list[_Turn] = []
        for name, counts in self._store.sending_counts().items():
            if name in self._datasets and counts.keys() & {PENDING, WAITING}:
                (waiting if WAITING in counts else ready).append(self._turn(name))
        sent_more = False
        for turn in sorted(ready, key=lambda each: each.next):
            if time.monotonic() >= turn.next:
                sent_more |= self._send(turn)
        if waiting and time.monotonic() >= self._next_ask:
            turn = min(waiting, key=lambda each: each.next)
            if time.monotonic() >= turn.next and self._send(turn):
                # 사람이 지금 화면에서 확인하고 있으므로, 기다리던 나머지에도 곧 다시 물어본다.
                for each in waiting:
                    each.ask.reset()
                    each.next = min(each.next, time.monotonic())
                sent_more = True
        return sent_more

    def _turn(self, name: str) -> _Turn:
        """데이터셋의 차례. 처음 보는 데이터셋이면 바로 보낼 수 있다."""
        if name not in self._turns:
            sender = PieceSender(
                self._datasets[name],
                store=self._store,
                keys=self._keys,
                audit=self._audit,
                connections=self._connections,
            )
            self._turns[name] = _Turn(self._datasets[name], sender)
        return self._turns[name]

    def _send(self, turn: _Turn) -> bool:
        """요청 하나를 보내고 다음 차례를 정한다. 바로 이어서 보내도 되면 참이다.

        서버가 요청은 받았지만 이 데이터셋의 조각을 받지 않았으면, 이 데이터셋만 쉰다. 다른 곳에서
        보내고 있으면 그쪽에 맡긴다.
        """
        name = turn.dataset.name
        turn.next = time.monotonic()
        try:
            with self._store.sending(turn.dataset, 0.0) as mine:
                if not mine:
                    turn.next = time.monotonic() + LOOK_EVERY
                    return False
                sent = turn.sender.send()
        except ApiError as exc:
            if exc.status != ANSWERED:
                raise
            self._report(name, exc)
            turn.next = time.monotonic() + turn.pause.longer()
            return False
        turn.pause.reset()
        if sent is None:
            return False
        self._report(name, sent)
        if sent.waiting:
            self._next_ask = time.monotonic() + ASK_APART
            turn.next = time.monotonic() + turn.ask.longer()
            return False
        turn.ask.reset()
        return True

    def _report(self, name: str, found: Sent | CollectError) -> None:
        """보낸 결과나 까닭을 알린다. 보낸 것 없이 앞과 같은 까닭이면 알리지 않는다."""
        if isinstance(found, Sent):
            reason = found.waiting
            is_news = bool(found.done or found.left_out or found.problems)
        else:
            reason = str(found)
            is_news = False
        if not is_news and reason == self._told.get(name, ""):
            return
        self._told[name] = reason
        if self._on_send is not None:
            self._on_send(found)


class _Pause:
    """쉬는 시간(초). 거듭 쉴 때마다 두 배씩, 끝의 값까지 늘어난다."""

    def __init__(self, first: float, longest: float) -> None:
        """처음과 끝의 값을 정한다."""
        self._first = self._now = first
        self._longest = longest

    def longer(self) -> float:
        """이번에 쉴 시간. 다음에는 더 길어진다."""
        found = self._now
        self._now = min(found * 2, self._longest)
        return found

    def reset(self) -> None:
        """처음 값부터 다시 쉰다."""
        self._now = self._first


class _Turn:
    """켜 둔 보내기에서 데이터셋 하나의 차례 — 보내는 쪽과, 다시 보낼 시각과, 쉬는 시간."""

    def __init__(self, dataset: Dataset, sender: PieceSender) -> None:
        """바로 보낼 수 있는 차례를 만든다."""
        self.dataset = dataset
        self.sender = sender
        self.next = 0.0
        self.pause = _Pause(FIRST_PAUSE, LONGEST_PAUSE)
        self.ask = _Pause(FIRST_ASK, LONGEST_ASK)


def _as_collect_error(exc: CollectError | OSError) -> CollectError:
    """알릴 오류. 시스템의 오류는 글에 경로가 있을 수 있어 종류만 적는다."""
    return exc if isinstance(exc, CollectError) else CollectError(type(exc).__name__)


def column_names(columns: Sequence[str]) -> list[str]:
    """받은 칸의 이름마다, 데이터베이스의 열로 쓸 이름을 정한다.

    영문 이름은 `elementId`를 `element_id`로 바꾸듯 소문자와 밑줄로 맞춘다. 영문이 아닌 글자가 든
    이름은 뜻 없는 이름으로 바꾼다. 원래 이름은 따로 보내므로 받는 쪽에서 볼 수 있다.
    """
    found: list[str] = []
    for column in columns:
        digest = hashlib.sha256(column.encode("utf-8")).hexdigest()[:8]
        name = re.sub("[^a-z0-9]+", "_", _HUMP.sub("_", column).lower()).strip("_")
        if not name or _NOT_ASCII.search(column):
            name = f"c_{digest}"
        elif not name[0].isalpha():
            name = f"c_{name}"
        if len(name) > _NAME_LENGTH or name in found:
            name = f"{name[: _NAME_LENGTH - 9]}_{digest}"
        found.append(name)
    return found


def _slice(conditions: Mapping[str, Any]) -> str:
    """조각의 조회 조건을 적은 글. 조건이 같으면 언제나 같은 글이다. 너무 길면 해시로 적는다."""
    if not conditions:
        return "all"
    text = json.dumps(conditions, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text) <= _SLICE_LENGTH:
        return text
    return f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


def _row_lines(piece: SavedPiece) -> bytes:
    """행마다 값을 열의 차례대로 적은 JSON 배열 한 줄. 줄의 차례도 언제나 같다."""
    return b"".join(
        sorted(_json_line([row[column] for column in piece.columns]) for row in piece.rows)
    )


def _json_line(value: object) -> bytes:
    """JSON 한 줄. 끝에 줄바꿈이 있다."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _bundle(dataset: Dataset, packed: _Packed, anchor: Anchor | None) -> dict[str, object]:
    """조각 하나를 알리는 묶음 — 어디에서 온 것인지와 표의 모양.

    타입은 짐작하지 않고 모두 글자라고 적는다. 표의 모양은 서버에서 사람이 정한다. 묶음으로 바꾸는
    데이터셋이면 열쇠의 값마다 표의 행을 보낸 행으로 모두 바꿔 달라고 적는다.
    """
    piece = packed.piece
    names = dict(zip(piece.columns, column_names(piece.columns), strict=True))
    keys = [names[name] for name in dataset.key]
    connection = get_connection(dataset.connection)
    return {
        "format_version": FORMAT_VERSION,
        "notes": f"{connection.title}. {connection.terms}".strip()[:_NOTES_LENGTH],
        "source": {
            "service": SERVICE,
            "service_version": __version__,
            "dataset": dataset.name,
            "run_id": piece.run_id,
            "piece_no": piece.piece_no,
            "slice": packed.slice,
            "collected_at": piece.collected_at,
            "content_sha256": hashlib.sha256(packed.lines).hexdigest(),
            "anchor": None if anchor is None else asdict(anchor),
        },
        "tables": [
            {
                "target_table": dataset.name,
                "increment_mode": "upsert" if dataset.unique else "replace",
                "upsert_keys": keys,
                "primary_key": keys if dataset.unique else [],
                "rows_read": len(piece.rows),
                "row_count": len(piece.rows),
                "columns": [
                    {
                        "target_column": target,
                        "source_column": source,
                        "type": "text",
                        "nullable": source not in dataset.key,
                    }
                    for source, target in names.items()
                ],
            }
        ],
    }


def _description(dataset: Dataset, found: DatasetDescription) -> dict[str, object]:
    """데이터셋 하나의 이름과 뜻을 알리는 글. 넣는 방법과 열쇠는 조각마다 알리므로 적지 않는다."""
    names = dict(zip(found.columns, column_names(list(found.columns)), strict=True))
    return {
        "format_version": FORMAT_VERSION,
        "service": SERVICE,
        "datasets": [
            {
                "dataset": dataset.name,
                "target": dataset.name,
                "label": found.label,
                "row_meaning": found.row_meaning,
                "description": found.description,
                "renewed": [names[name] for name in found.renewed],
                "columns": [
                    _described_column(names[name], column) for name, column in found.columns.items()
                ],
            }
        ],
    }


def _described_column(name: str, column: ColumnDescription) -> dict[str, str]:
    """열 하나의 이름과 뜻."""
    found = {
        "name": name,
        "label": column.label,
        "description": column.description,
        "type": column.type,
        "sensitivity": column.sensitivity,
    }
    if column.not_personal:
        found |= {"replacement": "keep", "reason": column.not_personal}
    return found


def _read_reply(status: int, content: bytes, pieces: Sequence[SavedPiece]) -> _Reply:
    """서버의 답을 조각마다 읽는다. 받지 않은 조각이 있어도 나머지의 답은 모두 읽는다."""
    reply = decode_json_object(content)
    if status != ANSWERED or reply is None or reply.get("ok") is not True:
        raise _refusal(status, reply)
    data = reply.get("data")
    given = data.get("pieces") if isinstance(data, dict) else None
    items = given if isinstance(given, list) else []
    answers: list[Answer] = []
    left_out = 0
    trouble: ApiError | None = None
    for piece, item in zip(pieces, items, strict=False):
        error = item.get("error") if isinstance(item, dict) else None
        if isinstance(error, dict) and not _is_other_content(error):
            trouble = trouble or _refusal(status, item)
            continue
        read = _answer(piece, item)
        if read is None:
            trouble = trouble or _unreadable(status)
            continue
        answers.append(read[0])
        left_out += read[1]
    if len(items) != len(pieces):
        trouble = trouble or _unreadable(status)
    return _Reply(answers, left_out, _notes(reply.get("notes")), trouble)


def _is_other_content(error: Mapping[str, Any]) -> bool:
    """같은 번호로 다른 내용을 이미 받았다는 오류인지 본다. 다시 보내도 답이 같다."""
    return error.get("code") == CONFLICT and error.get("where") == _PIECE_NUMBER


def _answer(piece: SavedPiece, item: object) -> tuple[Answer, int] | None:
    """조각 하나의 답과 서버가 뺀 행의 수. 번호가 다르거나 모르는 답이면 `None`이다."""
    if not isinstance(item, dict):
        return None
    if (item.get("run_id"), item.get("piece_no")) != (piece.run_id, piece.piece_no):
        return None
    state = CONFLICT if isinstance(item.get("error"), dict) else item.get("state")
    left_out = 0
    text: str | None = None
    if state == CONFLICT:
        text = _error_text(item["error"])
    elif state == WAITING:
        text = _reasons(item)
    elif state in _FINISHED:
        left_out = _left_out(item.get("report"))
        text = f"서버가 틀렸다고 뺀 행 {left_out:,}개" if left_out else None
    else:
        return None
    batch_id = item.get("batch_id")
    batch = None if batch_id is None else str(batch_id)
    return Answer(piece.run_id, piece.piece_no, state, batch, text), left_out


def _reasons(item: Mapping[str, Any]) -> str:
    """사람의 확인을 기다리는 까닭과, 그 까닭이 가리키는 컬럼. 새 표면 모든 컬럼이라 적지 않는다."""
    reasons, columns = item.get("reasons"), item.get("columns")
    codes = [str(each) for each in reasons] if isinstance(reasons, list) else []
    text = ", ".join(_REASONS.get(code, code) for code in codes)
    if isinstance(columns, list) and columns and "new_table" not in codes:
        shown = ", ".join(str(each) for each in columns[:10])
        text += f"(컬럼: {shown}{' 등' if len(columns) > 10 else ''})"
    return text


def _left_out(report: object) -> int:
    """서버가 틀렸다고 뺀 행의 수. 오류 이름마다 센 것을 더한다."""
    rejected = report.get("rejected") if isinstance(report, dict) else None
    counts = rejected.values() if isinstance(rejected, dict) else ()
    return sum(count for count in counts if isinstance(count, int))


def _notes(given: object) -> list[str]:
    """답에 붙은 알림. 토큰의 기한이 가까운 것 등이다."""
    notes = given if isinstance(given, list) else []
    return [str(note["message"]) for note in notes if isinstance(note, dict) and "message" in note]


def _refusal(status: int, reply: Mapping[str, Any] | None) -> ApiError:
    """서버가 요청이나 조각을 받지 않은 까닭. 상태에 따라 할 일을 덧붙인다."""
    error = reply.get("error") if reply is not None else None
    found = error if isinstance(error, dict) else {}
    text = " ".join(filter(None, (_error_text(found), _HINTS.get(status))))
    return ApiError(DATABASE, str(found.get("code") or f"HTTP {status}"), text, status=status)


def _error_text(error: Mapping[str, Any]) -> str:
    """오류의 까닭과 할 일."""
    return " ".join(str(error[name]) for name in ("message", "what_to_do") if error.get(name))


def _unreadable(status: int) -> ApiError:
    """답의 모양이 정해진 것과 다를 때의 오류."""
    text = "서버의 답을 알아볼 수 없습니다. 이 프로그램이나 서버를 새 판으로 바꾸세요."
    return ApiError(DATABASE, INVALID_RESPONSE, text, status=status)
