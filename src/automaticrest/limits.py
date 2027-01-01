"""요청 한도 — 서비스마다 정한 수를 넘지 않게 기다리거나 멈춘다. 보낸 횟수는 파일에 적는다."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from automaticrest.collect.client import CollectError
from automaticrest.connections import Connection, Limits, get_connection
from automaticrest.files import lock_file, write_private
from automaticrest.settings import config_dir

#: 이보다 오래 기다려야 하면 기다리지 않고 멈춘다(초).
MAX_WAIT = 60.0
#: 한도의 단위마다 화면에 보여 줄 이름과 길이(초).
UNITS: Mapping[str, tuple[str, int]] = {
    "second": ("1초", 1),
    "minute": ("1분", 60),
    "hour": ("1시간", 60 * 60),
    "day": ("하루", 24 * 60 * 60),
}
#: 사용자가 정할 수 있는 가장 큰 수.
MAX_LIMIT = 1_000_000_000

_DAY = 24 * 60 * 60
#: 한국 시간과 UTC의 차이(초).
_KOREA = 9 * 60 * 60
#: 다른 프로세스가 적는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 30.0

_SCHEMA = (
    # 지난 하루에 보낸 요청. `scope`는 함께 세는 이름이고 `time`은 보낸 시각이다.
    "CREATE TABLE IF NOT EXISTS sent (scope TEXT NOT NULL, time REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS sent_time ON sent (scope, time)",
    # 서비스가 한도를 넘었다며 알려 준, 다시 보낼 수 있는 시각.
    "CREATE TABLE IF NOT EXISTS paused (scope TEXT PRIMARY KEY, until REAL NOT NULL)",
)


class LimitError(CollectError):
    """한도를 읽거나 보낸 횟수를 적지 못했을 때. 요청은 보내지 않는다."""


class RequestLimitReached(CollectError):
    """한도에 닿아 요청을 보내지 않고 멈췄을 때. `retry_at`에 다시 할 수 있는 시각이 있다."""


def _limit_connection(name: str) -> Connection:
    """이 연결의 한도를 쓰는 연결. 다른 연결과 함께 세지 않으면 자기 자신이다."""
    connection = get_connection(name)
    if connection.counted_with is None:
        return connection
    return get_connection(connection.counted_with)


#: 한도를 함께 세기 전에 연결마다 따로 두던 파일의 이름이다.
_OLD_FILES = {"sec": ("sec_www",)}


class LimitStore:
    """사용자가 자기 키에 맞게 고친 한도를 설정 폴더에 둔다.

    연결마다 파일이 하나 있고, 한도를 함께 쓰는 연결은 그 파일을 같이 쓴다. 고친 단위만 담으며,
    고치지 않은 단위는 연결에 정해진 수를 쓴다.
    """

    def __init__(self, folder: Path | None = None) -> None:
        """한도를 두는 폴더를 정한다. 주지 않으면 설정 폴더 아래의 `limits`다."""
        self._folder = config_dir() / "limits" if folder is None else folder

    def get(self, name: str) -> Limits:
        """지금 쓰는 한도. 고친 단위가 있으면 그 수를 쓴다."""
        limits = _limit_connection(name).limits
        first: dict[str, int | None] = {unit: getattr(limits, unit) for unit in UNITS}
        now = {**first, **self.changed(name)}
        return Limits(
            now["second"], now["minute"], now["hour"], now["day"], korean_day=limits.korean_day
        )

    def changed(self, name: str) -> dict[str, int | None]:
        """사용자가 고친 단위와 수. `None`은 그 단위로 세지 않는다는 뜻이다."""
        path = next((each for each in self._paths(name) if each.exists()), self._path(name))
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            return _checked(saved)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise LimitError(
                f"고친 요청 한도를 읽지 못했습니다({type(exc).__name__}): {path}. "
                f"automaticrest limit reset {name} 명령으로 처음 값으로 되돌릴 수 있습니다."
            ) from None

    def save(self, name: str, changes: Mapping[str, int | None]) -> Limits:
        """준 단위의 한도만 고치고, 지금 쓰는 한도를 돌려준다. 수가 틀리면 `ValueError`다."""
        path = self._path(name)
        checked = _checked(changes)
        lock_path = path.parent / ".lock"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.touch(mode=0o600)
            lock = lock_file(lock_path, _LOCK_TIMEOUT)
            if lock is None:
                raise LimitError(
                    "다른 곳에서 같은 한도를 고치고 있어 저장하지 못했습니다. "
                    "그쪽이 끝난 뒤에 다시 하세요."
                )
            with closing(lock):
                merged = {**self.changed(name), **checked}
                write_private(path, f"{json.dumps(merged)}\n")
        except (OSError, sqlite3.Error) as exc:
            raise LimitError(f"요청 한도를 저장하지 못했습니다({type(exc).__name__}).") from None
        return self.get(name)

    def reset(self, name: str) -> bool:
        """고친 한도를 지우고 처음 값으로 되돌린다. 고친 것이 없으면 거짓이다."""
        paths = self._paths(name)
        if not paths[0].parent.exists():
            return False
        lock_path = paths[0].parent / ".lock"
        try:
            lock_path.touch(mode=0o600)
            lock = lock_file(lock_path, _LOCK_TIMEOUT)
            if lock is None:
                raise LimitError(
                    "다른 곳에서 같은 한도를 고치고 있어 되돌리지 못했습니다. "
                    "그쪽이 끝난 뒤에 다시 하세요."
                )
            with closing(lock):
                removed = False
                for path in paths:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise LimitError(
                            f"요청 한도를 되돌리지 못했습니다({type(exc).__name__})."
                        ) from None
                    removed = True
                return removed
        except (OSError, sqlite3.Error) as exc:
            raise LimitError(f"요청 한도를 되돌리지 못했습니다({type(exc).__name__}).") from None

    def _path(self, name: str) -> Path:
        """연결 하나의 한도 파일 경로. 목록에 있는 이름만 받는다."""
        return self._folder / f"{_limit_connection(name).name}.json"

    def _paths(self, name: str) -> list[Path]:
        """지금 쓰는 파일과, 한도를 합치기 전에 쓰던 파일. 앞의 것을 먼저 읽는다."""
        current = self._path(name)
        old = _OLD_FILES.get(current.stem, ())
        return [current, *(self._folder / f"{each}.json" for each in old)]


class RequestCounter:
    """보낸 요청을 파일에 적어 센다. 프로그램을 다시 켜거나 여럿이 함께 써도 이어서 센다."""

    def __init__(self, path: Path | None = None) -> None:
        """횟수를 적는 파일을 정한다. 주지 않으면 설정 폴더의 `requests.sqlite3`다."""
        self._path = config_dir() / "requests.sqlite3" if path is None else path

    def take(self, scope: str, limits: Limits, title: str) -> None:
        """보내도 되는 때까지 기다린 뒤 요청 하나를 적는다. 보내기 바로 전에 부른다.

        한도의 90%까지만 쓴다. `MAX_WAIT`보다 오래 기다려야 하면 적지 않고
        `RequestLimitReached`를 낸다. `title`은 오류의 글에 쓸 서비스 이름이다.
        """
        deadline: float | None = None
        while True:
            with self._transaction() as db:
                now = time.time()
                if deadline is None:
                    deadline = now + MAX_WAIT
                _drop_old(db, scope, now)
                free, reason = _next_free(db, scope, limits)
                if free <= now:
                    db.execute("INSERT INTO sent VALUES (?, ?)", (scope, now))
                    return
            # 기다리는 동안 다른 멈춤이 더해져도 처음부터 센 대기가 한도를 넘지 않게 한다.
            if free - now > MAX_WAIT or free > deadline:
                error = RequestLimitReached(
                    f"{title}에 요청을 보내지 않고 멈췄습니다({reason}). {retry_text(free)}"
                )
                error.retry_at = moment(free)
                raise error
            time.sleep(free - now)

    def pause(self, scope: str, seconds: float) -> float:
        """서비스가 알려 준 시간만큼 멈추고, 기존 대기보다 짧아지지 않게 종료 시각을 돌려준다."""
        with self._transaction() as db:
            now = time.time()
            _drop_old(db, scope, now)
            until = now + min(max(seconds, 0.0), _DAY)
            db.execute(
                "INSERT INTO paused (scope, until) VALUES (?, ?) "
                "ON CONFLICT(scope) DO UPDATE SET until = MAX(paused.until, excluded.until)",
                (scope, until),
            )
            row = db.execute("SELECT until FROM paused WHERE scope = ?", (scope,)).fetchone()
            return float(row[0]) if row is not None else until

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """쓰기 잠금을 잡은 트랜잭션. 읽거나 쓰지 못하면 `LimitError`를 낸다."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                self._path.touch(mode=0o600)
            with closing(
                sqlite3.connect(self._path, timeout=_LOCK_TIMEOUT, isolation_level=None)
            ) as db:
                db.execute("BEGIN IMMEDIATE")
                with db:
                    for statement in _SCHEMA:
                        db.execute(statement)
                    yield db
        except (OSError, sqlite3.Error) as exc:
            raise LimitError(
                f"보낸 요청의 수를 적지 못했습니다({type(exc).__name__}): {exc} [{self._path}]"
            ) from exc


def usable(limit: int) -> int:
    """한도 가운데 실제로 쓰는 수. 다른 프로그램이나 시계의 차이를 생각해 90%만 쓴다."""
    return max(1, limit * 9 // 10)


def retry_text(at: float) -> str:
    """다시 할 수 있는 시각을 이 컴퓨터의 시간대로 알리는 글."""
    shown = moment(at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    return f"{shown} 이후에 다시 할 수 있습니다."


def moment(at: float) -> datetime:
    """초 단위로 올린 시각(UTC). 이 시각이 되면 확실히 다시 할 수 있다."""
    return datetime.fromtimestamp(math.ceil(at), timezone.utc)


def _checked(values: object) -> dict[str, int | None]:
    """한도의 단위와 수를 확인한다."""
    if not isinstance(values, Mapping) or not UNITS.keys() >= values.keys():
        raise ValueError(f"한도의 단위는 {', '.join(UNITS)} 가운데 있어야 합니다.")
    for value in values.values():
        if value is not None and (type(value) is not int or not 1 <= value <= MAX_LIMIT):
            raise ValueError(f"한도는 1부터 {MAX_LIMIT:,}까지의 정수여야 합니다.")
    return dict(values)


def _drop_old(db: sqlite3.Connection, scope: str, now: float) -> None:
    """하루가 지난 요청을 지운다. 시계를 뒤로 돌려 아직 오지 않은 시각이 있으면 지금으로 당긴다."""
    db.execute("DELETE FROM sent WHERE scope = ? AND time <= ?", (scope, now - _DAY))
    # 끝난 멈춤은 지운다. 남기면 시계를 뒤로 돌렸을 때 이미 끝난 멈춤이 되살아난다.
    db.execute("DELETE FROM paused WHERE scope = ? AND until <= ?", (scope, now))
    db.execute("UPDATE sent SET time = ? WHERE scope = ? AND time > ?", (now, scope, now))
    latest = now + _DAY
    db.execute("UPDATE paused SET until = ? WHERE scope = ? AND until > ?", (latest, scope, latest))


def _next_free(db: sqlite3.Connection, scope: str, limits: Limits) -> tuple[float, str]:
    """다음 요청을 보낼 수 있는 시각과 그 까닭. 이미 지난 시각이면 지금 보내도 된다."""
    found = [(0.0, "")]
    row = db.execute("SELECT until FROM paused WHERE scope = ?", (scope,)).fetchone()
    if row is not None:
        found.append((row[0], "서비스가 요청 한도를 넘었다고 답함"))
    for unit, (name, seconds) in UNITS.items():
        limit: int | None = getattr(limits, unit)
        if limit is None:
            continue
        count = usable(limit)
        # 마지막에서 `count`번째 요청이 단위 시간을 벗어나야 하나를 더 보낼 수 있다.
        row = db.execute(
            "SELECT time FROM sent WHERE scope = ? ORDER BY time DESC LIMIT 1 OFFSET ?",
            (scope, count - 1),
        ).fetchone()
        if row is not None:
            korean = unit == "day" and limits.korean_day
            free = _next_korean_day(row[0]) if korean else row[0] + seconds
            found.append((free, f"{name} 한도 {limit:,}건 가운데 {count:,}건 보냄"))
    return max(found)


def _next_korean_day(at: float) -> float:
    """그 시각이 든 날의 다음 날 0시(한국 시간)."""
    return (math.floor((at + _KOREA) / _DAY) + 1) * _DAY - _KOREA
