"""수집 실행 — 조각을 차례로 받아 저장소에 넘긴다. 끊긴 수집은 남은 조각부터 이어받는다."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from automaticrest.audit import AuditLog, PieceRef
from automaticrest.catalog import CATALOG
from automaticrest.collect.client import CollectError, RateLimiter, mask_secret_in_rows
from automaticrest.datasets import Dataset, Piece, Plan, Sender
from automaticrest.keys import KeyStore
from automaticrest.load import DataStore, Loaded, RunRecord
from automaticrest.outbound import JointOutbound, Outbound
from automaticrest.sending import LiveSending, PieceSender, Sent

#: 마지막으로 끝낸 수집에 이어서 받을 때 겹쳐 보는 날. 원본이 며칠 늦게 올라오는 공시를 다시 본다.
OVERLAP = timedelta(days=7)
#: 공시를 접수한 날을 세는 시간대. 한국의 오늘은 미국의 오늘보다 늦지 않으므로 둘 다 이것으로 센다.
_KOREA = timezone(timedelta(hours=9))


class ResumeError(CollectError):
    """수집을 이어받을 수 없을 때."""


@dataclass(frozen=True)
class RunResult:
    """수집 하나의 번호와 이번에 저장한 결과."""

    run_id: str
    loaded: Loaded


@dataclass(frozen=True)
class Progress:
    """방금 저장을 마친 조각. `rows`는 그 조각에서 받은 행이다."""

    run_id: str
    piece_no: int
    piece_count: int
    loaded: Loaded
    rows: Sequence[Mapping[str, Any]] = field(default=(), repr=False)


def since_last(
    name: str,
    given: Mapping[str, object],
    *,
    store: DataStore | None = None,
    today: date | None = None,
) -> dict[str, object]:
    """원본을 받는 데이터셋에서, 주지 않은 기간을 채운 조건을 돌려준다.

    `end`는 오늘(한국 시각)이고, `start`는 조건이 같은 수집 가운데 끝까지 마친 것의 마지막 날보다
    `OVERLAP`만큼 앞이다. 그런 수집이 없으면 어디부터 받을지 알 수 없으므로 `ValueError`를 낸다.
    다른 데이터셋의 조건은 그대로 돌려준다.
    """
    found = CATALOG[name]
    filled = {key: value for key, value in given.items() if value is not None}
    if not found.originals:
        return filled
    today = datetime.now(_KOREA).date() if today is None else today
    filled.setdefault("end", today.isoformat())
    if "start" in filled:
        return filled
    # 기간 말고 다른 조건이 틀렸으면 그것부터 알린다.
    wanted = found.plan({**filled, "start": filled["end"]}).conditions
    days = [
        _last_day(record)
        for record in (DataStore() if store is None else store).finished_runs(name)
        if _targets(record.conditions) == _targets(wanted)
    ]
    if not days:
        raise ValueError(
            "이 조건으로 끝까지 모은 적이 없어 어디부터 받을지 알 수 없습니다. --start로 첫날을 "
            "정하세요. 한 번 끝까지 모으면 다음부터는 주지 않아도 이어서 받습니다."
        )
    start = max(days) - OVERLAP
    filled["start"] = min(start.isoformat(), str(wanted["end"]))
    return filled


def _last_day(record: RunRecord) -> date:
    """끝난 수집이 공시를 빠짐없이 본 마지막 날. 수집한 날보다 뒤의 공시는 보지 못했다."""
    seen = datetime.fromisoformat(record.started_at).astimezone(_KOREA).date()
    return min(seen, date.fromisoformat(record.conditions["end"]))


def _targets(conditions: Mapping[str, object]) -> dict[str, object]:
    """기간을 뺀 조건. 값이 여럿이면 차례와 겹친 것을 가리지 않는다."""
    return {
        key: sorted(set(value)) if isinstance(value, list) else value
        for key, value in conditions.items()
        if key not in ("start", "end")
    }


def collect(
    plan: Plan,
    *,
    store: DataStore | None = None,
    limiter: RateLimiter | None = None,
    keys: KeyStore | None = None,
    audit: AuditLog | None = None,
    on_start: Callable[[str], None] | None = None,
    on_piece: Callable[[Progress], None] | None = None,
    on_send: Callable[[Sent | CollectError], None] | None = None,
) -> RunResult:
    """수집 계획의 조각을 차례로 받아 저장한다. 요청은 켠 연결로만 나간다.

    API 키는 환경 변수, 보관한 키의 차례로 찾고, 없으면 시작하기 전에 `MissingApiKeyError`를
    낸다. 조각마다 받은 행을 한 번에 저장하므로, 도중에 오류가 나면 그 전까지 끝난 조각만
    남는다. `resume`으로 남은 조각을 이어받을 수 있다. 같은 수집을 다시 실행하면 처음부터
    받지만, 이미 있는 행이 두 번 들어가지는 않는다.

    요청 한도는 출구가 지키므로 `limiter`를 주지 않으면 요청 사이에 더 기다리지 않는다.
    시작하면 `on_start`에 수집 번호를 넘기고, 조각을 저장할 때마다 `on_piece`를 부른다.

    데이터베이스 연결을 켜 두었으면 저장한 조각을 이어서 보낸다. 그 데이터셋에서 아직 보내지
    않은 앞의 조각이 있으면 그것부터 보낸다. 보내지 못해도 수집은 이어지고, 보낸 결과나 보내지
    못한 까닭을 `on_send`에 넘긴다.
    """
    plan = _snapshot(plan)
    store = DataStore() if store is None else store
    key = _usable_key(plan, keys)
    run_id = f"run_{secrets.token_hex(16)}"
    with store.running(run_id):
        store.start_run(plan.dataset, run_id, plan.conditions, len(plan.pieces))
        if on_start is not None:
            on_start(run_id)
        sending = _sending(plan, store, keys, audit, on_send)
        return _fetch(plan, run_id, (), store, limiter, key, audit, on_piece, sending)


def resume(
    run_id: str,
    *,
    store: DataStore | None = None,
    limiter: RateLimiter | None = None,
    keys: KeyStore | None = None,
    audit: AuditLog | None = None,
    on_piece: Callable[[Progress], None] | None = None,
    on_send: Callable[[Sent | CollectError], None] | None = None,
) -> RunResult:
    """끝나지 않은 수집에서 남은 조각만 받는다. 나머지는 `collect`와 같다.

    저장을 마친 조각은 다시 받지 않고, 받다가 끊긴 조각은 처음부터 받는다. 이미 끝난 수집이면
    아무것도 받지 않는다. 그런 번호의 수집이 없으면 `ValueError`, 지금 다른 곳에서 돌고 있는
    수집이면 `RunInUseError`, 그때와 똑같이 나눌 수 없는 수집이면 `ResumeError`를 낸다.
    """
    store = DataStore() if store is None else store
    record = store.run(run_id)
    if record is None:
        raise ValueError("그런 번호의 수집이 없습니다. automaticrest run show 명령으로 보세요.")
    with store.running(run_id):
        done = store.finished_pieces(run_id)
        if set(done) == set(range(1, record.piece_count + 1)):
            return RunResult(run_id, Loaded())
        plan = _snapshot(_same_plan(record, done))
        key = _usable_key(plan, keys)
        sending = _sending(plan, store, keys, audit, on_send)
        return _fetch(plan, run_id, done, store, limiter, key, audit, on_piece, sending)


def _sending(
    plan: Plan,
    store: DataStore,
    keys: KeyStore | None,
    audit: AuditLog | None,
    on_send: Callable[[Sent | CollectError], None] | None,
) -> LiveSending:
    """모으는 동안 조각을 이어서 보낼 것을 만든다. 연결이 꺼져 있으면 아무것도 보내지 않는다."""
    sender = PieceSender(plan.dataset, store=store, keys=keys, audit=audit)
    return LiveSending(sender, plan.dataset, store=store, on_send=on_send)


def _same_plan(record: RunRecord, done: dict[int, dict[str, object]]) -> Plan:
    """기록에 남은 조건으로 계획을 다시 만들고, 끝난 조각이 그때와 같은지 확인한다."""
    found = CATALOG.get(record.dataset)
    if found is not None and isinstance(record.conditions, dict):
        try:
            plan = found.plan(record.conditions)
        except ValueError:
            plan = None
        if (
            plan is not None
            and len(plan.pieces) == record.piece_count
            and all(1 <= number <= len(plan.pieces) for number in done)
            and all(
                json.loads(json.dumps(dict(plan.pieces[number - 1].conditions))) == conditions
                for number, conditions in done.items()
            )
        ):
            return plan
    raise ResumeError(
        f"{record.dataset} 수집을 그때와 똑같이 나눌 수 없어 이어받지 못합니다. "
        "같은 조건으로 처음부터 다시 모으세요."
    )


def _snapshot(plan: Plan) -> Plan:
    """계획을 시작할 때 모습으로 베껴 둔다. 도는 동안 원래 계획이 바뀌어도 흔들리지 않는다."""
    try:
        conditions = _json_copy(plan.conditions)
        pieces = tuple(Piece(_json_copy(piece.conditions), piece.fetch) for piece in plan.pieces)
    except (TypeError, ValueError) as exc:
        raise ValueError("수집 조건은 JSON으로 적을 수 있어야 합니다.") from exc
    return Plan(plan.dataset, conditions, pieces)


def _json_copy(conditions: object) -> dict[str, object]:
    """조건을 저장소에 적을 JSON 모양으로 베낀다."""
    text = json.dumps(conditions, ensure_ascii=False, allow_nan=False)
    copied = json.loads(text.encode("utf-8"))
    if not isinstance(copied, dict):
        raise ValueError("수집 조건은 JSON으로 적을 수 있어야 합니다.")
    return copied


def _usable_key(plan: Plan, keys: KeyStore | None) -> str:
    """수집에 쓸 API 키를 찾는다. 조건에 키가 들어 있으면 `ValueError`를 낸다."""
    key = (KeyStore() if keys is None else keys).require(plan.dataset.connection)
    conditions = dict(plan.conditions)
    if mask_secret_in_rows([conditions], key) != [conditions]:
        raise ValueError("조건에 API 키가 들어 있습니다. 키는 automaticrest key set으로 넣으세요.")
    return key


def _outlet(dataset: Dataset, piece: PieceRef, audit: AuditLog | None) -> Sender:
    """조각 하나의 요청이 나갈 출구."""
    if dataset.also:
        return JointOutbound(dataset.connections, piece=piece, audit=audit)
    return Outbound(dataset.connection, piece=piece, audit=audit)


def _fetch(
    plan: Plan,
    run_id: str,
    done: Container[int],
    store: DataStore,
    limiter: RateLimiter | None,
    key: str,
    audit: AuditLog | None,
    on_piece: Callable[[Progress], None] | None,
    sending: LiveSending,
) -> RunResult:
    """`done`에 없는 조각을 차례로 받아 저장하고, 이어서 보낸다."""
    limiter = RateLimiter(0.0) if limiter is None else limiter
    total = Loaded()
    try:
        for piece_no, piece in enumerate(plan.pieces, start=1):
            if piece_no in done:
                continue
            ref = PieceRef(plan.dataset.name, run_id, piece_no)
            send = _outlet(plan.dataset, ref, audit)
            started = datetime.now(timezone.utc)
            received = piece.fetch(send, limiter, key)
            loaded = store.load_piece(
                plan.dataset, run_id, piece_no, piece.conditions, received, collected_at=started
            )
            total += loaded
            if on_piece is not None:
                on_piece(Progress(run_id, piece_no, len(plan.pieces), loaded, received))
            sending.piece_saved()
    except CollectError:
        # 한도에 닿아 멈춘 때에도 그때까지 저장한 조각은 보낸다.
        sending.finish()
        raise
    sending.finish()
    return RunResult(run_id, total)
