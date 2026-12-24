"""적재 — 받은 조각을 저장소에 넣고, 저장한 데이터를 CSV로 내보낸다.

저장소는 데이터 폴더의 SQLite 파일 하나다. 어디에 어떻게 저장하는지는 이 모듈만 안다.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from automaticrest.collect.client import CollectError, replace_lone_surrogates, write_rows_csv
from automaticrest.datasets import Dataset
from automaticrest.settings import data_dir

#: 다른 프로세스가 저장하는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 30.0
#: 수집의 잠금을 기다리는 시간(초). 돌고 있는지 잠깐 확인하는 것과 겹칠 때만 기다린다.
_RUN_LOCK_TIMEOUT = 1.0
#: 행마다 붙는 칸 — 지금 값을 넣은 수집 번호와 조각 번호. CSV에는 내보내지 않는다.
_ORIGIN = ("_run_id", "_piece_no")
#: 행마다 붙는 칸 — 그 값을 마지막으로 받은 조각의 `collected_at`. CSV에는 내보내지 않는다.
_COLLECTED = "_collected_at"

_SCHEMA = (
    # 수집 하나. 조각이 `piece_count`개 모두 `pieces`에 있으면 끝난 수집이다.
    "CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, "
    "conditions TEXT NOT NULL, piece_count INTEGER NOT NULL, started_at TEXT NOT NULL)",
    # 저장을 마친 조각. 행과 한 번에 저장하므로, 여기에 있으면 그 조각의 행이 모두 들어간 것이다.
    # `collected_at`은 조각을 받기 시작한 시각이다.
    "CREATE TABLE IF NOT EXISTS pieces (run_id TEXT NOT NULL, piece_no INTEGER NOT NULL, "
    "conditions TEXT NOT NULL, collected_at TEXT NOT NULL, received INTEGER NOT NULL, "
    "added INTEGER NOT NULL, changed INTEGER NOT NULL, unchanged INTEGER NOT NULL, "
    "PRIMARY KEY (run_id, piece_no))",
    # 새 값으로 바뀌거나 사라진 행의 옛 값(`row`는 JSON)과, 그 행을 넣은 조각과 바꾼 조각.
    "CREATE TABLE IF NOT EXISTS replaced_rows (dataset TEXT NOT NULL, row TEXT NOT NULL, "
    "run_id TEXT NOT NULL, piece_no INTEGER NOT NULL, "
    "replaced_by_run_id TEXT NOT NULL, replaced_by_piece_no INTEGER NOT NULL)",
)

_Cells = dict[str, str | None]


class LoadError(CollectError):
    """받은 데이터를 저장하거나 저장한 데이터를 읽지 못했을 때."""


class RunInUseError(LoadError):
    """수집이 지금 다른 곳에서 돌고 있을 때."""


@dataclass(frozen=True)
class Loaded:
    """받은 행의 수와, 그 가운데 새로 더한 것, 값을 바꾼 것, 이미 같은 값이 있던 것의 수.

    더 나중에 받은 값이 이미 있어 넣지 않은 행은 `unchanged`에 든다. `removed`는 묶음을 다시
    받았을 때 그 안에서 사라진 행의 수다. 받은 행에는 들지 않는다.
    """

    received: int = 0
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: int = 0

    def __add__(self, other: Loaded) -> Loaded:
        """두 결과의 수를 더한다."""
        return Loaded(
            self.received + other.received,
            self.added + other.added,
            self.changed + other.changed,
            self.unchanged + other.unchanged,
            self.removed + other.removed,
        )


@dataclass(frozen=True)
class RunRecord:
    """저장소에 남은 수집 하나. `loaded`는 끝난 조각의 합이고, 사라진 행의 수는 담지 않는다."""

    run_id: str
    dataset: str
    conditions: dict[str, Any]
    piece_count: int
    pieces_done: int
    started_at: str
    loaded: Loaded


class DataStore:
    """이 PC의 저장소. 데이터셋마다 표가 하나씩 있다.

    값은 모두 글자로 저장하고 없는 값은 `NULL`이다. 같은 행은 한 번만 들어가며, 다시 받은 값이
    다르면 새 값으로 바꾸고 옛 값은 `replaced_rows` 표에 남긴다. 무엇이 같은 행인지는
    데이터셋의 열쇠가 정한다. 수집 둘이 겹쳐 먼저 받기 시작한 값이 나중에 와도, 더 나중에 받기
    시작한 값은 바꾸지 않는다.
    """

    def __init__(self, path: Path | None = None) -> None:
        """저장소 파일을 정한다. 주지 않으면 데이터 폴더의 `data.sqlite3`다."""
        self.path = data_dir() / "data.sqlite3" if path is None else path
        self._locks = self.path.parent / "locks"

    @contextmanager
    def running(self, run_id: str) -> Iterator[None]:
        """수집이 도는 동안 잠가 둔다. 다른 곳에서 이미 돌고 있으면 `RunInUseError`를 낸다.

        수집마다 있는 빈 파일을 잠그므로, 프로그램이 갑자기 끝나도 운영체제가 잠금을 푼다. 파일은
        수집을 끝까지 마치면 지운다.
        """
        path = self._locks / run_id
        with self._errors("저장소에 쓰지"):
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600)
            lock = _lock(path, _RUN_LOCK_TIMEOUT)
        if lock is None:
            raise RunInUseError(
                f"지금 다른 곳에서 돌고 있는 수집입니다: {run_id}. "
                "그쪽이 멈춘 뒤에 이어받을 수 있습니다."
            )
        with closing(lock):
            yield
        with suppress(OSError):
            path.unlink()

    def start_run(
        self, dataset: Dataset, run_id: str, conditions: Mapping[str, object], piece_count: int
    ) -> None:
        """수집을 시작한 일을 남긴다. 조각을 저장하기 전에 한 번 부른다."""
        with self._errors("저장소에 쓰지"):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self.path.touch(mode=0o600)
            with self._transaction() as db:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(
                    "INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
                    (
                        run_id,
                        dataset.name,
                        _json(conditions),
                        piece_count,
                        _time_text(datetime.now(timezone.utc)),
                    ),
                )

    def load_piece(
        self,
        dataset: Dataset,
        run_id: str,
        piece_no: int,
        conditions: Mapping[str, object],
        rows: Sequence[Mapping[str, Any]],
        *,
        collected_at: datetime,
    ) -> Loaded:
        """방금 받은 조각의 행과 끝났다는 표시를 한 번에 저장한다. 실패하면 둘 다 남지 않는다.

        `collected_at`은 저장하는 시각이 아니라 조각을 받기 시작한 시각이다.
        """
        cells = _checked_cells(dataset, rows)
        started = _time_text(collected_at)
        with self._errors("저장소에 쓰지"), self._transaction() as db:
            if _is_finished(db, run_id, piece_no):
                raise LoadError(
                    f"{run_id} 수집의 {piece_no}번 조각은 이미 저장했습니다. 같은 수집을 다른 "
                    "곳에서 이어받고 있는지 확인하세요."
                )
            loaded = Loaded(len(rows), unchanged=len(rows) - len(cells))
            if cells:
                columns = _prepare_table(db, dataset, cells)
                store = _upsert if dataset.unique else _replace_groups
                loaded += store(db, dataset, columns, cells, (run_id, piece_no), started)
            db.execute(
                "INSERT INTO pieces VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    piece_no,
                    _json(conditions),
                    started,
                    loaded.received,
                    loaded.added,
                    loaded.changed,
                    loaded.unchanged,
                ),
            )
        return loaded

    def export_csv(self, dataset: Dataset, path: Path) -> Path:
        """저장한 데이터셋을 열쇠 차례로 늘어놓아 CSV로 내보내고 경로를 돌려준다."""
        return write_rows_csv(self.rows(dataset), path)

    def rows(self, dataset: Dataset, limit: int | None = None) -> list[_Cells]:
        """저장한 행을 열쇠 차례로 앞에서부터 `limit`개 읽는다. 데이터가 없으면 `LoadError`."""
        with self._errors("저장소를 읽지"):
            rows = self._read(dataset, limit) if self.path.is_file() else []
        if not rows:
            raise LoadError(f"저장한 {dataset.name} 데이터가 없습니다.")
        return rows

    def runs(self, limit: int) -> list[RunRecord]:
        """마지막에 시작한 수집부터 `limit`개를 돌려준다."""
        return self._runs("1", (), limit)

    def run(self, run_id: str) -> RunRecord | None:
        """번호로 수집을 찾는다."""
        return next(iter(self._runs("r.run_id = ?", (run_id,), 1)), None)

    def last_unfinished(self) -> RunRecord | None:
        """끝나지 않고 멈춘 수집 가운데 마지막에 시작한 것. 지금 돌고 있는 수집은 뺀다."""
        found = self._runs("COUNT(p.piece_no) < r.piece_count", (), -1)
        return next((record for record in found if not self._is_running(record.run_id)), None)

    def _is_running(self, run_id: str) -> bool:
        """수집을 지금 어디에선가 잠그고 있는지 본다."""
        path = self._locks / run_id
        if not path.is_file():
            return False
        with self._errors("저장소를 읽지"):
            lock = _lock(path, 0.0)
        if lock is None:
            return True
        lock.close()
        return False

    def finished_pieces(self, run_id: str) -> dict[int, dict[str, Any]]:
        """수집에서 저장을 마친 조각의 번호와 조건."""
        query = "SELECT piece_no, conditions FROM pieces WHERE run_id = ?"
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            return {number: json.loads(text) for number, text in db.execute(query, (run_id,))}

    def _runs(self, having: str, values: tuple[str, ...], limit: int) -> list[RunRecord]:
        """조건에 맞는 수집을 마지막에 시작한 것부터 읽는다."""
        if not self.path.is_file():
            return []
        query = (
            "SELECT r.run_id, r.dataset, r.conditions, r.piece_count, COUNT(p.piece_no), "
            "r.started_at, TOTAL(p.received), TOTAL(p.added), TOTAL(p.changed), "
            "TOTAL(p.unchanged) FROM runs r LEFT JOIN pieces p ON p.run_id = r.run_id "
            f"GROUP BY r.run_id HAVING {having} ORDER BY r.started_at DESC, r.rowid DESC LIMIT ?"
        )
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            return [
                RunRecord(
                    run_id, name, json.loads(text), count, done, started, Loaded(*map(int, sums))
                )
                for run_id, name, text, count, done, started, *sums in db.execute(
                    query, (*values, limit)
                )
            ]

    def _read(self, dataset: Dataset, limit: int | None) -> list[_Cells]:
        """표의 행을 열쇠 차례로 읽는다. 표가 없으면 빈 목록이다."""
        with closing(self._connect()) as db:
            columns = _data_columns(db, dataset)
            if not columns:
                return []
            query = (
                f"SELECT {_names(columns)} FROM {_name(dataset.name)} "
                f"ORDER BY {_names(dataset.key)}, _rowid_ LIMIT ?"
            )
            found = db.execute(query, (-1 if limit is None else limit,))
            return [dict(zip(columns, row, strict=True)) for row in found]

    def _connect(self) -> sqlite3.Connection:
        """저장소 파일을 연다. 트랜잭션은 `_transaction`으로 직접 연다."""
        return sqlite3.connect(self.path, timeout=_LOCK_TIMEOUT, isolation_level=None)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """쓰기 잠금을 잡은 트랜잭션. 오류로 끝나면 되돌린다."""
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    @contextmanager
    def _errors(self, action: str) -> Iterator[None]:
        """파일과 SQLite의 오류를 `LoadError`로 바꾼다."""
        try:
            yield
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise LoadError(
                f"{action} 못했습니다({type(exc).__name__}): {exc} [{self.path}]"
            ) from exc


def _lock(path: Path, timeout: float) -> sqlite3.Connection | None:
    """빈 SQLite 파일을 잠근다. 돌려준 연결을 닫으면 풀린다. 이미 잠겨 있으면 `None`이다."""
    db = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    try:
        # 아무것도 적지 않으므로 되돌리는 데 쓰는 파일도 만들지 않는다.
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as exc:
        db.close()
        if "locked" in str(exc):
            return None
        raise
    return db


def _checked_cells(dataset: Dataset, rows: Sequence[Mapping[str, Any]]) -> list[_Cells]:
    """값을 글자로 바꾸고 열쇠를 확인한다.

    열쇠 칸이 비었으면 `LoadError`다. 행마다 열쇠가 다른 데이터셋이면 똑같이 겹친 행은 하나만
    남기고, 열쇠가 같은데 값이 다른 행이 있으면 `LoadError`다. 그대로 넣으면 행이 두 번
    들어가거나 사라지기 때문이다. 묶음으로 바꾸는 데이터셋이면 겹친 행도 모두 남긴다.
    """
    found: dict[tuple[str | None, ...], _Cells] = {}
    every: list[_Cells] = []
    for row in rows:
        cells = {name: _text(value) for name, value in row.items()}
        key = tuple(cells.get(name) for name in dataset.key)
        if None in key:
            raise LoadError(
                f"{dataset.name}: 받은 행에 열쇠 칸({', '.join(dataset.key)})이 없습니다."
            )
        if not dataset.unique:
            every.append(cells)
        elif found.setdefault(key, cells) != cells:
            raise LoadError(f"{dataset.name}: 열쇠가 같은데 값이 다른 행을 받았습니다: {key}")
    return list(found.values()) if dataset.unique else every


def _prepare_table(db: sqlite3.Connection, dataset: Dataset, rows: Sequence[_Cells]) -> list[str]:
    """받은 칸이 모두 있도록 표를 만들거나 열을 더하고, 데이터 열의 이름을 돌려준다."""
    received = list(dict.fromkeys(name for row in rows for name in row))
    columns = _data_columns(db, dataset)
    if not columns:
        _create_table(db, dataset, received)
    else:
        if not dataset.unique and _has_primary_key(db, dataset):
            _rebuild_table(db, dataset, columns)
        existing = _table_columns(db, dataset)
        for name in (*received, _COLLECTED):
            if name not in existing:
                db.execute(f"ALTER TABLE {_name(dataset.name)} ADD COLUMN {_name(name)} TEXT")
    return _data_columns(db, dataset)


def _create_table(db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str]) -> None:
    """데이터셋의 표를 만든다. 열쇠마다 한 행이면 열쇠를 기본 키로, 묶음이면 색인으로 둔다."""
    parts = [f"{_name(name)} TEXT NOT NULL" for name in dataset.key]
    parts += [f"{_name(name)} TEXT" for name in columns if name not in dataset.key]
    parts += [f"{_ORIGIN[0]} TEXT NOT NULL", f"{_ORIGIN[1]} INTEGER NOT NULL"]
    parts.append(f"{_COLLECTED} TEXT")
    if dataset.unique:
        parts.append(f"PRIMARY KEY ({_names(dataset.key)})")
    db.execute(f"CREATE TABLE {_name(dataset.name)} ({', '.join(parts)})")
    if not dataset.unique:
        index = _name(f"{dataset.name}__key")
        db.execute(f"CREATE INDEX {index} ON {_name(dataset.name)} ({_names(dataset.key)})")


def _rebuild_table(db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str]) -> None:
    """열쇠마다 한 행만 두던 표를 묶음을 두는 표로 다시 만들고, 행을 그대로 옮긴다."""
    table, old = _name(dataset.name), _name(f"{dataset.name}__old")
    every = _names(_table_columns(db, dataset))
    db.execute(f"ALTER TABLE {table} RENAME TO {old}")
    _create_table(db, dataset, columns)
    db.execute(f"INSERT INTO {table} ({every}) SELECT {every} FROM {old} ORDER BY _rowid_")
    db.execute(f"DROP TABLE {old}")


def _upsert(
    db: sqlite3.Connection,
    dataset: Dataset,
    columns: Sequence[str],
    rows: Sequence[_Cells],
    origin: tuple[str, int],
    collected_at: str,
) -> Loaded:
    """새 행은 더하고 값이 달라진 행은 바꾼다. 값이 같은 행은 받은 시각만 새로 적는다.

    더 나중에 받기 시작한 조각이 넣거나 확인한 행은 건드리지 않는다.
    """
    table = _name(dataset.name)
    where = " AND ".join(f"{_name(name)} = ?" for name in dataset.key)
    every = [*columns, *_ORIGIN, _COLLECTED]
    select = f"SELECT {_names(every)} FROM {table} WHERE {where}"
    insert = f"INSERT INTO {table} ({_names(every)}) VALUES ({', '.join('?' * len(every))})"
    update = f"UPDATE {table} SET {', '.join(f'{_name(name)} = ?' for name in every)} WHERE {where}"
    confirm = f"UPDATE {table} SET {_COLLECTED} = ? WHERE {where}"
    added = changed = 0
    for row in rows:
        key = [row[name] for name in dataset.key]
        values = tuple(row.get(name) for name in columns)
        saved = db.execute(select, key).fetchone()
        if saved is None:
            db.execute(insert, (*values, *origin, collected_at))
            added += 1
        elif _is_newer(saved[-1], collected_at):
            continue
        elif saved[: len(columns)] != values:
            _keep_old(db, dataset, columns, saved[:-1], origin)
            db.execute(update, (*values, *origin, collected_at, *key))
            changed += 1
        else:
            db.execute(confirm, (collected_at, *key))
    return Loaded(added=added, changed=changed, unchanged=len(rows) - added - changed)


def _replace_groups(
    db: sqlite3.Connection,
    dataset: Dataset,
    columns: Sequence[str],
    rows: Sequence[_Cells],
    origin: tuple[str, int],
    collected_at: str,
) -> Loaded:
    """열쇠가 같은 행의 묶음마다, 받은 행에 없는 옛 행은 빼고 새 행은 더한다.

    똑같은 행이 여러 개면 개수까지 맞춘다. 묶음 안에서 새 행과 빠진 행이 짝을 이루는 만큼은
    바뀐 것으로 센다. 더 나중에 받기 시작한 조각이 넣거나 확인한 묶음은 건드리지 않는다.
    """
    table = _name(dataset.name)
    where = " AND ".join(f"{_name(name)} = ?" for name in dataset.key)
    every = [*columns, *_ORIGIN, _COLLECTED]
    select = f"SELECT {_names(every)}, _rowid_ FROM {table} WHERE {where} ORDER BY _rowid_"
    insert = f"INSERT INTO {table} ({_names(every)}) VALUES ({', '.join('?' * len(every))})"
    confirm = f"UPDATE {table} SET {_COLLECTED} = ? WHERE {where}"
    groups: dict[tuple[str | None, ...], list[tuple[str | None, ...]]] = defaultdict(list)
    for row in rows:
        key = tuple(row[name] for name in dataset.key)
        groups[key].append(tuple(row.get(name) for name in columns))
    total = Loaded()
    for key, received in groups.items():
        found = db.execute(select, key).fetchall()
        if any(_is_newer(old[-2], collected_at) for old in found):
            total += Loaded(unchanged=len(received))
            continue
        saved: dict[tuple[str | None, ...], list[tuple[Any, ...]]] = defaultdict(list)
        for old in found:
            saved[old[: len(columns)]].append(old)
        new = []
        for values in received:
            if saved[values]:
                saved[values].pop()
            else:
                new.append(values)
        gone = [old for left in saved.values() for old in left]
        for old in gone:
            _keep_old(db, dataset, columns, old[:-2], origin)
            db.execute(f"DELETE FROM {table} WHERE _rowid_ = ?", (old[-1],))
        db.executemany(insert, [(*values, *origin, collected_at) for values in new])
        db.execute(confirm, (collected_at, *key))
        changed = min(len(new), len(gone))
        total += Loaded(
            added=len(new) - changed,
            changed=changed,
            unchanged=len(received) - len(new),
            removed=len(gone) - changed,
        )
    return total


def _keep_old(
    db: sqlite3.Connection,
    dataset: Dataset,
    columns: Sequence[str],
    saved: Sequence[Any],
    origin: tuple[str, int],
) -> None:
    """바꾸거나 뺄 행(데이터 칸 뒤에 그 행을 넣은 조각이 붙은 것)을 `replaced_rows`에 남긴다."""
    old = dict(zip(columns, saved, strict=False))
    db.execute(
        "INSERT INTO replaced_rows VALUES (?, ?, ?, ?, ?, ?)",
        (dataset.name, _json(old), *saved[len(columns) :], *origin),
    )


def _is_finished(db: sqlite3.Connection, run_id: str, piece_no: int) -> bool:
    """이미 저장을 마친 조각인지 본다."""
    query = "SELECT 1 FROM pieces WHERE run_id = ? AND piece_no = ?"
    return db.execute(query, (run_id, piece_no)).fetchone() is not None


def _is_newer(saved: str | None, collected_at: str) -> bool:
    """저장된 값을 이 조각보다 나중에 받기 시작했는지 본다.

    받은 시각이 없는 값은 옛 값이다. 아직 오지 않은 시각은 시계가 틀렸을 때 적힌 것이라 믿지 않는다.
    """
    return saved is not None and collected_at < saved <= _time_text(datetime.now(timezone.utc))


def _table_columns(db: sqlite3.Connection, dataset: Dataset) -> list[str]:
    """표에 있는 모든 열의 이름. 표가 없으면 빈 목록이다."""
    return [
        name for (name,) in db.execute("SELECT name FROM pragma_table_info(?)", (dataset.name,))
    ]


def _has_primary_key(db: sqlite3.Connection, dataset: Dataset) -> bool:
    """열쇠마다 한 행만 두는 표인지 본다."""
    query = "SELECT 1 FROM pragma_table_info(?) WHERE pk > 0"
    return db.execute(query, (dataset.name,)).fetchone() is not None


def _data_columns(db: sqlite3.Connection, dataset: Dataset) -> list[str]:
    """표에 있는 데이터 열의 이름. 표가 없으면 빈 목록이다."""
    return [name for name in _table_columns(db, dataset) if name not in (*_ORIGIN, _COLLECTED)]


def _text(value: object) -> str | None:
    """저장할 글자. 없는 값은 `None`이고, UTF-8로 쓸 수 없는 글자는 U+FFFD로 바꾼다."""
    return None if value is None else replace_lone_surrogates(str(value))


def _name(name: str) -> str:
    """SQL에 넣을 표나 열의 이름."""
    return '"' + name.replace('"', '""') + '"'


def _names(names: Sequence[str]) -> str:
    """SQL에 넣을 이름의 목록."""
    return ", ".join(_name(name) for name in names)


def _json(value: Mapping[str, object]) -> str:
    """사람이 읽을 수 있는 JSON 글자."""
    return json.dumps(value, ensure_ascii=False)


def _time_text(at: datetime) -> str:
    """저장할 시각. 늘 같은 모양의 UTC라서 글자끼리 견줘도 앞뒤가 맞는다."""
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds")
