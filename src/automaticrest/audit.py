"""감사 로그 — 보낸 요청, 연결을 켜고 끈 일, 키를 넣고 지운 일을 남긴다. 더하기만 한다."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import time
import urllib.parse
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from automaticrest.collect.client import CollectError
from automaticrest.files import write_private
from automaticrest.settings import audit_dir, config_dir

#: 기록에 담는 칸, 요청 내용의 해시, 이어진 해시의 형식 번호. 바꾸면 새 번호를 쓴다.
RECORD_FORMAT = 4
MAC_FORMAT = 1
CHAIN_FORMAT = 1

#: 해시의 머리말에 넣는 이 서비스의 이름.
_SERVICE = b"rest"
#: 첫 기록 앞에 있는 것으로 치는 해시.
_FIRST_CHAIN = bytes(32)
_SECRET_BYTES = 32
#: 다른 프로세스가 기록하는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 30.0


def _guard(event: str, condition: str = "") -> str:
    """더하기 말고 다른 방법으로 표를 바꾸면 거절하는 SQLite 규칙."""
    return (
        f"CREATE TRIGGER {event.lower().replace(' ', '_')} BEFORE {event} {condition} BEGIN "
        "SELECT RAISE(ABORT, '감사 로그의 기록은 고치거나 지울 수 없습니다.'); END"
    )


_SCHEMA = (
    "CREATE TABLE log (id TEXT NOT NULL)",
    "CREATE TABLE records (seq INTEGER PRIMARY KEY, body TEXT NOT NULL, chain TEXT NOT NULL)",
    _guard("UPDATE ON log"),
    _guard("DELETE ON log"),
    _guard("INSERT ON log", "WHEN EXISTS (SELECT 1 FROM log)"),
    _guard("UPDATE ON records"),
    _guard("DELETE ON records"),
    _guard(
        "INSERT ON records",
        "WHEN NEW.seq IS NOT (SELECT COALESCE(MAX(seq), 0) + 1 FROM records)",
    ),
)


class AuditLogError(CollectError):
    """감사 로그를 쓰거나 읽지 못했을 때."""


@dataclass(frozen=True)
class PieceRef:
    """요청이 어느 수집의 몇 번째 조각인지. 저장소의 수집 기록과 같은 번호를 쓴다."""

    dataset: str
    run_id: str
    piece_no: int


@dataclass(frozen=True)
class SentRequest:
    """보내기 전의 기록을 남긴 요청 하나. 끝난 뒤의 기록을 같은 번호로 잇는다."""

    request_id: str
    connection: str
    destination: str
    started: float
    piece: PieceRef | None = None
    attempt: int = 1


@dataclass(frozen=True)
class AuditRecord:
    """기록 하나. `body`는 저장한 JSON 글자 그대로다."""

    seq: int
    body: str


@dataclass(frozen=True)
class AuditCheck:
    """검사 결과. `unknown`은 맞는지 틀린지 확인할 수 없다는 뜻이다."""

    status: Literal["ok", "broken", "unknown"]
    count: int
    message: str


@dataclass(frozen=True)
class Anchor:
    """로그가 어디까지 적혔는지. 마지막 기록의 번호와 해시, 그것을 읽은 시각이다.

    로그와 떨어진 곳에 맡겨 두면, 나중에 로그의 끝이 잘리거나 바뀌었는지 견줘 볼 수 있다.
    """

    log_id: str
    seq: int
    chain: str
    read_at: str


@dataclass(frozen=True)
class _Mark:
    """마지막 표시 — 로그의 이름, 마지막 번호, 그 기록의 해시."""

    log_id: str
    seq: int
    chain: str


class AuditLog:
    """설정 폴더 아래의 감사 로그. 여러 프로그램이 함께 써도 차례대로 하나씩 더한다."""

    def __init__(self, *, via: str = "python") -> None:
        """`via`는 무엇으로 한 일인지다. 기록마다 계정과 함께 적는다."""
        self._path = audit_dir() / "audit.sqlite3"
        self._secret_path = config_dir() / "audit-secret.json"
        self._mark_path = config_dir() / "audit-mark.json"
        self._via = via

    def request_blocked(
        self, connection: str, destination: str, *, piece: PieceRef | None = None
    ) -> None:
        """꺼진 연결이라 보내지 않은 요청을 남긴다."""
        fields = {"connection": connection, "destination": destination, **_piece_fields(piece)}
        self._append("request", "blocked", fields)

    def request_started(
        self,
        connection: str,
        destination: str,
        content: bytes,
        *,
        piece: PieceRef | None = None,
        attempt: int = 1,
    ) -> SentRequest:
        """요청을 보내기 전에 남긴다. 내용(`request_content`)은 해시로만 적는다.

        같은 요청을 다시 보낼 때도 요청 번호는 새로 만들고, 몇 번째 시도인지(`attempt`)를 적는다.
        """
        request_id = f"req_{secrets.token_hex(16)}"
        fields = {
            "request_id": request_id,
            "connection": connection,
            "destination": destination,
            **_piece_fields(piece),
            "attempt": attempt,
            "sent_bytes": len(content),
        }
        self._append("request", "sending", fields, content=content)
        return SentRequest(request_id, connection, destination, time.monotonic(), piece, attempt)

    def request_received(self, sent: SentRequest, status: int, received_bytes: int) -> None:
        """응답을 받은 요청을 남긴다. HTTP 오류 응답도 여기에 든다."""
        self._finish(sent, "received", {"status": status, "received_bytes": received_bytes})

    def request_failed(self, sent: SentRequest, error: BaseException) -> None:
        """응답을 받지 못한 요청을 남긴다. 오류와 그 까닭(`cause`)은 종류의 이름만 적는다."""
        outcome = {"error": type(error).__name__}
        if isinstance(error, CollectError) and error.cause is not None:
            outcome["cause"] = error.cause
        self._finish(sent, "failed", outcome)

    def connection_change(
        self,
        action: Literal["enable", "disable"],
        result: Literal["changing", "changed", "failed"],
        connection: str,
    ) -> None:
        """연결을 켜거나 끈 일을 남긴다."""
        self._append(f"connection.{action}", result, {"connection": connection})

    def key_change(
        self,
        action: Literal["set", "move", "remove"],
        result: Literal["changing", "changed", "failed"],
        connection: str,
    ) -> None:
        """API 키를 넣거나 옮기거나 지운 일을 남긴다. 키는 받지도 적지도 않는다."""
        self._append(f"key.{action}", result, {"connection": connection})

    def read(self, limit: int) -> list[AuditRecord]:
        """마지막 기록 `limit`개를 번호 차례로 돌려준다. 읽은 일도 기록한다."""
        if limit < 1:
            raise ValueError("limit은 1 이상의 정수여야 합니다.")
        if not self._path.is_file():
            return []
        with self._errors("읽지"), closing(self._connect()) as db:
            if _log_id(db) is None:
                return []
            rows = db.execute(
                "SELECT seq, CAST(body AS BLOB) FROM records ORDER BY seq DESC LIMIT ?", (limit,)
            ).fetchall()
        self._append("audit.read", "done", {"count": len(rows)})
        return [
            AuditRecord(seq, bytes(body).decode("utf-8", "replace")) for seq, body in rows[::-1]
        ]

    def anchor(self) -> Anchor | None:
        """로그가 지금 어디까지 적혔는지 읽는다. 아직 기록이 없으면 `None`이다.

        쓰기 잠금 안에서 시각까지 함께 읽으므로, 더 늦게 읽은 것의 번호가 더 작을 수 없다.
        """
        with self._errors("읽지"):
            if not self._path.is_file():
                return None
            with closing(self._connect()) as db, _write_lock(db):
                log_id = _log_id(db)
                if log_id is None:
                    return None
                seq, chain = _last(db)
                read_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                return Anchor(log_id, seq, chain.hex(), read_at)

    def verify(self) -> AuditCheck:
        """기록이 처음부터 끝까지 이어지고 마지막 표시와 맞는지 검사한다. 기록은 남기지 않는다."""
        with self._errors("읽지"):
            if not self._path.is_file():
                if self._read_mark() is None:
                    return AuditCheck("ok", 0, "아직 기록이 없습니다.")
                return AuditCheck("broken", 0, "마지막 표시는 있는데 기록 파일이 없습니다.")
            with closing(self._connect()) as db, _write_lock(db):
                return _check(db, self._read_mark())

    def _finish(self, sent: SentRequest, result: str, outcome: Mapping[str, object]) -> None:
        """끝난 요청을 보내기 전의 기록과 같은 요청 번호로 남긴다."""
        fields = {
            "request_id": sent.request_id,
            "connection": sent.connection,
            "destination": sent.destination,
            **_piece_fields(sent.piece),
            "attempt": sent.attempt,
            "elapsed_ms": round((time.monotonic() - sent.started) * 1000),
        }
        self._append("request", result, {**fields, **outcome})

    def _append(
        self,
        action: str,
        result: str,
        fields: Mapping[str, object],
        *,
        content: bytes | None = None,
    ) -> None:
        """기록 하나를 더하고 마지막 표시를 고친다. 하나라도 못 하면 `AuditLogError`."""
        with self._errors("쓰지"):
            for folder in (self._path.parent, self._mark_path.parent):
                folder.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                self._path.touch(mode=0o600)
            with closing(self._connect()) as db:
                with _write_lock(db):
                    log_id = _log_id(db) or _create_log(db)
                with _write_lock(db):
                    self._prepare_mark(db, log_id)
                    if content is not None:
                        request_id = str(fields["request_id"])
                        fields = {**fields, **self._content_fields(content, request_id)}
                    self._insert(db, log_id, action, result, fields)
                with _write_lock(db):
                    seq, chain = _last(db)
                    _write_json(self._mark_path, asdict(_Mark(log_id, seq, chain.hex())))

    def _insert(
        self,
        db: sqlite3.Connection,
        log_id: str,
        action: str,
        result: str,
        fields: Mapping[str, object],
    ) -> None:
        """기록 하나를 JSON 글자로 만들어 앞 기록에 이어 붙인다."""
        body = json.dumps(
            {
                "format": RECORD_FORMAT,
                "chain_format": CHAIN_FORMAT,
                "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "action": action,
                "result": result,
                "actor": {"account": _account(), "via": self._via},
                **fields,
            },
            separators=(",", ":"),
        )
        last, previous = _last(db)
        chain = chain_hash(log_id, last + 1, previous, body.encode("utf-8"))
        db.execute("INSERT INTO records VALUES (?, ?, ?)", (last + 1, body, chain.hex()))

    def _prepare_mark(self, db: sqlite3.Connection, log_id: str) -> None:
        """기록을 더하기 전에 마지막 표시를 본다.

        기록이 없는 새 로그면 0번을 가리키는 표시를 만든다. 기록이 있는데 표시가 없거나 로그와
        다르면, 표시를 새로 쓰기 전에 그 일부터 남긴다.
        """
        mark = self._read_mark()
        if mark is None:
            if _last(db)[0] > 0:
                self._insert(db, log_id, "audit.mark", "missing", {})
            else:
                _write_json(self._mark_path, asdict(_Mark(log_id, 0, _FIRST_CHAIN.hex())))
        elif not _matches(db, log_id, mark):
            self._insert(db, log_id, "audit.mark", "mismatch", {"mark": asdict(mark)})

    def _content_fields(self, content: bytes, request_id: str) -> dict[str, object]:
        """요청 내용의 해시와, 그것을 만든 형식과 비밀 값의 번호."""
        key_id, secret = self._secret()
        return {
            "content_mac": content_mac(secret, request_id, content),
            "mac_format": MAC_FORMAT,
            "mac_key_id": key_id,
        }

    def _secret(self) -> tuple[str, bytes]:
        """해시에 섞는 비밀 값과 그 번호. 파일이 없으면 만든다. 로그의 쓰기 잠금 안에서 부른다."""
        try:
            text = self._secret_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            key_id, secret = f"k{secrets.token_hex(4)}", secrets.token_bytes(_SECRET_BYTES)
            _write_json(self._secret_path, {"current": key_id, "secrets": {key_id: secret.hex()}})
            return key_id, secret
        try:
            saved = json.loads(text)
            key_id = str(saved["current"])
            secret = bytes.fromhex(saved["secrets"][key_id])
        except (ValueError, LookupError, TypeError):
            secret = b""
        if len(secret) != _SECRET_BYTES:
            raise ValueError(f"{self._secret_path} 파일의 모양이 다릅니다.")
        return key_id, secret

    def _read_mark(self) -> _Mark | None:
        """마지막 표시를 읽는다. 없거나 모양이 다르면 `None`."""
        try:
            saved = json.loads(self._mark_path.read_text(encoding="utf-8"))
            return _Mark(str(saved["log_id"]), int(saved["seq"]), str(saved["chain"]))
        except (FileNotFoundError, ValueError, LookupError, TypeError):
            return None

    def _connect(self) -> sqlite3.Connection:
        """로그 파일을 연다. 트랜잭션은 `_write_lock`으로 직접 연다."""
        return sqlite3.connect(self._path, timeout=_LOCK_TIMEOUT, isolation_level=None)

    @contextmanager
    def _errors(self, verb: str) -> Iterator[None]:
        """파일과 SQLite의 오류를 `AuditLogError`로 바꾼다."""
        try:
            yield
        except (OSError, sqlite3.Error, ValueError, OverflowError) as exc:
            raise AuditLogError(
                f"감사 로그를 {verb} 못했습니다({type(exc).__name__}): {exc}"
            ) from exc


def _piece_fields(piece: PieceRef | None) -> dict[str, object]:
    """요청이 속한 조각을 적는 칸. 조각 없이 보낸 요청이면 아무것도 적지 않는다."""
    return {} if piece is None else asdict(piece)


def request_content(
    method: str,
    host: str,
    target: str,
    *,
    key_param: str | None = None,
    key_segment: int | None = None,
) -> bytes:
    """해시로 만들 요청 내용 — 방법, 호스트, 경로, 이름순으로 늘어놓은 조건을 한 줄씩 잇는다.

    `target`은 호스트 뒤의 경로와 조건이다. 인코딩은 풀었다가 다시 하므로 보내는 쪽의 인코딩
    방식과 상관없다. 이름이 `key_param`인 조건과 `/`로 나눈 `key_segment`번째 경로 조각은 뺀다.
    """
    path, _, query = target.partition("?")
    segments = [
        _reencode(segment) for index, segment in enumerate(path.split("/")) if index != key_segment
    ]
    pairs = []
    for pair in query.split("&"):
        if not pair:
            continue
        name, _, value = pair.replace("+", " ").partition("=")
        if key_param is None or _decode(name) != key_param.encode("utf-8"):
            pairs.append((_reencode(name), _reencode(value)))
    pairs.sort(key=lambda pair: pair[0])
    lines = [method.upper(), host.lower(), "/".join(segments)]
    lines += [f"{name}={value}" for name, value in pairs]
    return "\n".join(lines).encode("utf-8")


def content_mac(secret: bytes, request_id: str, content: bytes) -> str:
    """비밀 값과 요청 번호를 섞은 요청 내용의 해시(형식 1번)."""
    head = b"\0".join((b"audit-content-v1", _SERVICE, request_id.encode("utf-8"), b""))
    return hmac.new(secret, head + hashlib.sha256(content).digest(), hashlib.sha256).hexdigest()


def chain_hash(log_id: str, seq: int, previous: bytes, body: bytes) -> bytes:
    """앞 기록의 해시와 기록의 글자를 이은 해시(형식 1번)."""
    head = b"\0".join((b"audit-chain-v1", _SERVICE, log_id.encode("utf-8"), b"%d" % seq, b""))
    return hashlib.sha256(head + previous + hashlib.sha256(body).digest()).digest()


def _decode(text: str) -> bytes:
    """퍼센트 인코딩을 푼다."""
    return urllib.parse.unquote_to_bytes(text.encode("utf-8", "surrogatepass"))


def _reencode(text: str) -> str:
    """퍼센트 인코딩을 풀었다가, 영문자·숫자·`-._~`만 남기고 다시 인코딩한다."""
    return urllib.parse.quote_from_bytes(_decode(text), safe="")


@contextmanager
def _write_lock(db: sqlite3.Connection) -> Iterator[None]:
    """쓰기 잠금을 잡은 트랜잭션. 오류로 끝나면 되돌린다."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    db.commit()


def _log_id(db: sqlite3.Connection) -> str | None:
    """로그의 이름. 아직 만들지 않은 로그면 `None`."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'log'").fetchone() is None:
        return None
    row = db.execute("SELECT id FROM log").fetchone()
    return None if row is None else str(row[0])


def _create_log(db: sqlite3.Connection) -> str:
    """빈 파일에 표를 만들고 로그의 이름을 정한다."""
    for statement in _SCHEMA:
        db.execute(statement)
    log_id = f"log_{secrets.token_hex(16)}"
    db.execute("INSERT INTO log VALUES (?)", (log_id,))
    return log_id


def _last(db: sqlite3.Connection) -> tuple[int, bytes]:
    """마지막 기록의 번호와 해시. 기록이 없으면 0번이다."""
    row = db.execute("SELECT seq, chain FROM records ORDER BY seq DESC LIMIT 1").fetchone()
    return (0, _FIRST_CHAIN) if row is None else (int(row[0]), bytes.fromhex(row[1]))


def _matches(db: sqlite3.Connection, log_id: str, mark: _Mark) -> bool:
    """마지막 표시가 가리키는 기록이 로그에 그대로 있는지 본다. 0번은 첫 기록의 앞이다."""
    if mark.log_id != log_id:
        return False
    if mark.seq == 0:
        return mark.chain == _FIRST_CHAIN.hex()
    row = db.execute("SELECT chain FROM records WHERE seq = ?", (mark.seq,)).fetchone()
    return row is not None and row[0] == mark.chain


def _check(db: sqlite3.Connection, mark: _Mark | None) -> AuditCheck:
    """이어진 해시를 처음부터 다시 계산하고 마지막 표시와 맞춰 본다."""
    log_id = _log_id(db)
    count = 0
    previous = _FIRST_CHAIN
    troubles: dict[str, int] = {}
    if log_id is not None:
        for seq, body, chain in db.execute(
            "SELECT seq, CAST(body AS BLOB), CAST(chain AS BLOB) FROM records ORDER BY seq"
        ):
            count += 1
            expected = chain_hash(log_id, count, previous, body or b"")
            if seq != count or chain != expected.hex().encode("ascii"):
                return AuditCheck(
                    "broken", count - 1, f"{count}번 기록이 앞 기록과 이어지지 않습니다."
                )
            previous = expected
            trouble = _mark_trouble(body)
            if trouble is not None:
                troubles.setdefault(trouble, count)
    if mark is not None and (log_id is None or not _matches(db, log_id, mark)):
        return AuditCheck("broken", count, f"마지막 표시({mark.seq}번)와 맞는 기록이 없습니다.")
    if "mismatch" in troubles:
        seq = troubles["mismatch"]
        return AuditCheck("broken", count, f"{seq}번을 적을 때 로그가 마지막 표시와 달랐습니다.")
    if mark is None and count:
        return AuditCheck("unknown", count, "마지막 표시가 없어 확인할 수 없습니다.")
    if "missing" in troubles:
        seq = troubles["missing"]
        return AuditCheck(
            "unknown", count, f"{seq}번을 적을 때 마지막 표시가 없어 그 앞은 확인할 수 없습니다."
        )
    return AuditCheck("ok", count, f"기록 {count:,}개가 모두 이어지고 마지막 표시와 맞습니다.")


def _mark_trouble(body: bytes) -> str | None:
    """마지막 표시에 문제가 있었다는 기록이면 그 결과(`missing`, `mismatch`)를 돌려준다."""
    try:
        record = json.loads(body)
        return str(record["result"]) if record["action"] == "audit.mark" else None
    except (ValueError, LookupError, TypeError):
        return None


def _account() -> str:
    """프로그램을 실행한 운영체제 계정의 이름."""
    if sys.platform == "win32":
        return os.getlogin()
    import pwd

    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return f"uid:{os.getuid()}"


def _write_json(path: Path, data: Mapping[str, object]) -> None:
    """내 계정만 읽는 JSON 파일로 저장한다."""
    write_private(path, json.dumps(data))
