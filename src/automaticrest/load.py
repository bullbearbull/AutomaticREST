"""적재 — 받은 조각을 저장소에 넣고, 저장한 데이터를 CSV로 내보내거나 보낼 조각으로 꺼낸다.

저장소는 데이터 폴더의 SQLite 파일 하나다. 어디에 어떻게 저장하는지는 이 모듈만 안다.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Collection, Generator, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from automaticrest.collect.client import CollectError, replace_lone_surrogates, write_rows_csv
from automaticrest.datasets import Dataset
from automaticrest.files import lock_file
from automaticrest.settings import data_dir

#: 다른 프로세스가 저장하는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 30.0
#: 수집의 잠금을 기다리는 시간(초). 돌고 있는지 잠깐 확인하는 것과 겹칠 때만 기다린다.
_RUN_LOCK_TIMEOUT = 1.0
#: 행마다 붙는 칸 — 지금 값을 넣은 수집 번호와 조각 번호. CSV에는 내보내지 않는다.
_ORIGIN = ("_run_id", "_piece_no")
#: 행마다 붙는 칸 — 그 값을 마지막으로 받은 조각의 `collected_at`. CSV에는 내보내지 않는다.
_COLLECTED = "_collected_at"
#: SQLite가 열 이름에서 가리지 않는 ASCII 영문 대소문자.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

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
    # 데이터 열이 처음 생긴 조각. 옛 행을 남길 때 그 행보다 뒤에 생긴 열은 빼기 위해 적는다.
    "CREATE TABLE IF NOT EXISTS dataset_columns (dataset TEXT NOT NULL, "
    "column_name TEXT NOT NULL, run_id TEXT NOT NULL, piece_no INTEGER NOT NULL, "
    "PRIMARY KEY (dataset, column_name))",
)

#: 데이터베이스로 보내기 시작할 때 만드는 표. 보내지 않으면 만들지 않는다.
_SENDING_SCHEMA = (
    # 보낼 조각과 그 결과. `piece_row`는 `pieces`에 적힌 차례이고, `columns`는 처음 보낼 때의
    # 열이다. 그 뒤에 표에 열이 늘어도 같은 조각은 같은 모양으로 다시 보낸다.
    "CREATE TABLE IF NOT EXISTS sendings (run_id TEXT NOT NULL, piece_no INTEGER NOT NULL, "
    "dataset TEXT NOT NULL, collected_at TEXT NOT NULL, piece_row INTEGER NOT NULL, "
    "status TEXT NOT NULL, columns TEXT, batch_id TEXT, message TEXT, "
    "PRIMARY KEY (run_id, piece_no))",
    "CREATE INDEX IF NOT EXISTS sendings_left ON sendings (dataset, collected_at, piece_row) "
    "WHERE status IN ('pending', 'waiting')",
    "CREATE INDEX IF NOT EXISTS sendings_row ON sendings (dataset, piece_row)",
    "CREATE INDEX IF NOT EXISTS replaced_rows_origin ON replaced_rows (dataset, run_id, piece_no)",
    "CREATE INDEX IF NOT EXISTS replaced_rows_by "
    "ON replaced_rows (dataset, replaced_by_run_id, replaced_by_piece_no)",
)
#: 아직 보내지 않은 조각과, 보냈지만 받는 쪽에서 사람의 확인을 기다리는 조각.
PENDING = "pending"
WAITING = "waiting"
#: 보낼 행이 없어 보내지 않은 조각.
EMPTY = "empty"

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


@dataclass(frozen=True)
class ColumnChange:
    """한 칸의 옛 값과 새 값."""

    column: str
    old: str | None
    new: str | None


@dataclass(frozen=True)
class RowChange:
    """값이 바뀐 행 하나. `key`는 열쇠 칸, `columns`는 바뀐 칸만 담는다."""

    key: _Cells
    columns: tuple[ColumnChange, ...]


@dataclass(frozen=True)
class RunChanges:
    """수집 하나가 바꾼 행과, 묶음 데이터셋에서 없어지거나 새로 생긴 행."""

    run_id: str
    changed: list[RowChange]
    added: list[_Cells]
    disappeared: list[_Cells]


@dataclass(frozen=True)
class SavedPiece:
    """저장한 조각 하나와, 그 조각이 새로 넣거나 바꾼 행. 언제 다시 꺼내도 내용이 같다.

    묶음으로 바꾸는 데이터셋이면 조각이 바꾼 묶음마다, 그때의 행을 모두 담는다.
    """

    dataset: str
    run_id: str
    piece_no: int
    conditions: dict[str, Any]
    collected_at: str
    columns: list[str]
    rows: list[_Cells]


@dataclass(frozen=True)
class Answer:
    """보낸 조각 하나에 대한 답."""

    run_id: str
    piece_no: int
    status: str
    batch_id: str | None = None
    message: str | None = None


_Pieces = Generator[SavedPiece, None, None]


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
        lock = self._lock(run_id, _RUN_LOCK_TIMEOUT)
        if lock is None:
            raise RunInUseError(
                f"지금 다른 곳에서 돌고 있는 수집입니다: {run_id}. "
                "그쪽이 멈춘 뒤에 이어받을 수 있습니다."
            )
        with closing(lock):
            yield
        with suppress(OSError):
            (self._locks / run_id).unlink()

    def _lock(self, name: str, timeout: float) -> sqlite3.Connection | None:
        """이름마다 있는 빈 파일을 잠근다. 다른 곳에서 잠그고 있으면 `None`이다."""
        path = self._locks / name
        with self._errors("저장소에 쓰지"):
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600)
            return lock_file(path, timeout)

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
                columns, added_columns = _prepare_table(db, dataset, cells, (run_id, piece_no))
                cells = _canonical_cells(cells, columns)
                store = _upsert if dataset.unique else _replace_groups
                loaded += store(
                    db, dataset, columns, cells, (run_id, piece_no), started, added_columns
                )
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

    def changes(self, dataset: Dataset, run_id: str | None = None, limit: int = 20) -> RunChanges:
        """수집 하나가 바꾼 행을 앞에서부터 `limit`개까지 읽는다. 없으면 마지막 수집이다.

        새 값은 그 수집이 쓴 값이다. 그 뒤에 다시 바뀐 행도 그때의 값으로 보여 준다.
        묶음 데이터셋이면 바뀐 행 대신 없어진 행과 새로 생긴 행을 보여 준다. 저장소는
        읽기만 하고 바꾸지 않는다.
        """
        if limit < 1:
            raise ValueError("보여 줄 수는 1 이상이어야 합니다.")
        if not self.path.is_file():
            raise LoadError("저장한 데이터가 없습니다.")
        with self._errors("저장소를 읽지"), closing(self._connect_readonly()) as db:
            db.execute("BEGIN")
            found = self._change_run(db, dataset, run_id)
            columns = _data_columns(db, dataset)
            if not columns or not _has_table(db, "replaced_rows") or not _has_table(db, "pieces"):
                return RunChanges(found, [], [], [])
            if dataset.unique:
                changed = _changed_rows(db, dataset, columns, found, limit)
                return RunChanges(found, changed, [], [])
            added, disappeared = _group_changes(db, dataset, columns, found, limit)
            return RunChanges(found, [], added, disappeared)

    def _change_run(self, db: sqlite3.Connection, dataset: Dataset, run_id: str | None) -> str:
        """변경 내용을 볼 수집 번호. 준 번호가 이 데이터셋의 것이 아니면 `LoadError`다."""
        if not _has_table(db, "runs"):
            raise LoadError("저장한 데이터가 없습니다.")
        if run_id is None:
            query = (
                "SELECT run_id FROM runs WHERE dataset = ? "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1"
            )
            found = db.execute(query, (dataset.name,)).fetchone()
        else:
            query = "SELECT run_id FROM runs WHERE run_id = ? AND dataset = ?"
            found = db.execute(query, (run_id, dataset.name)).fetchone()
        if found is None:
            raise LoadError(
                "그런 수집이 없습니다. automaticrest run show 명령으로 보세요."
                if run_id is not None
                else "저장한 데이터가 없습니다."
            )
        return str(found[0])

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
            lock = lock_file(path, 0.0)
        if lock is None:
            return True
        lock.close()
        return False

    def finished_pieces(self, run_id: str) -> dict[int, dict[str, Any]]:
        """수집에서 저장을 마친 조각의 번호와 조건."""
        query = "SELECT piece_no, conditions FROM pieces WHERE run_id = ?"
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            return {number: json.loads(text) for number, text in db.execute(query, (run_id,))}

    @contextmanager
    def sending(self, dataset: Dataset, timeout: float) -> Iterator[bool]:
        """데이터셋을 보내는 동안 잠가 둔다. 다른 곳에서 보내고 있어 잠그지 못하면 거짓이다."""
        lock = self._lock(f"sending-{dataset.name}", timeout)
        if lock is None:
            yield False
            return
        with closing(lock):
            yield True

    def unsent(self, dataset: Dataset, limit: int, *, careful: bool) -> _Pieces:
        """아직 보내지 않은 조각을 받은 차례대로 `limit`개까지 꺼낸다.

        보내기를 켜기 전에 모은 조각도 나온다. `careful`이 참이면, 맨 앞의 조각이 확인을 기다리고
        있거나 아직 하나도 넣지 않은 데이터셋에서 하나만 꺼낸다. 받지 않을 행을 되풀이해 보내지
        않으려는 것이다.
        """
        if not self.path.is_file():
            return
        with self._errors("저장소에 쓰지"), self._transaction() as db:
            columns = _data_columns(db, dataset)
            _prepare_sending(db, dataset, columns)
            if careful and _is_unconfirmed(db, dataset):
                limit = 1
            pieces = _freeze_columns(db, dataset, columns, limit)
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            # 읽는 도중에 다른 곳에서 행을 옮기지 못하도록 한 트랜잭션에서 읽는다.
            db.execute("BEGIN")
            later: _LaterRows | None = None
            for run_id, piece_no, collected_at, piece_row, frozen, conditions in pieces:
                names = json.loads(frozen)
                piece = (run_id, piece_no)
                if not names:
                    rows = []
                elif dataset.unique:
                    rows = _rows_of_piece(db, dataset, names, piece)
                else:
                    if later is None:
                        later = _replaced_after(db, dataset, min(each[3] for each in pieces))
                    rows = _groups_of_piece(db, dataset, names, piece, piece_row, later)
                given = json.loads(conditions)
                yield SavedPiece(dataset.name, run_id, piece_no, given, collected_at, names, rows)

    def is_unconfirmed(self, dataset: Dataset) -> bool:
        """받는 쪽이 이 데이터셋의 모양을 아직 확인하지 않았을 수 있는지 본다."""
        if not self.path.is_file():
            return True
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            return not _has_table(db, "sendings") or _is_unconfirmed(db, dataset)

    def settle(self, answers: Sequence[Answer]) -> None:
        """보낸 조각의 답을 적는다."""
        with self._errors("저장소에 쓰지"), self._transaction() as db:
            db.executemany(
                "UPDATE sendings SET status = ?, batch_id = ?, message = ? "
                "WHERE run_id = ? AND piece_no = ?",
                [(a.status, a.batch_id, a.message, a.run_id, a.piece_no) for a in answers],
            )

    def send_again(self, dataset: Dataset) -> None:
        """이미 보낸 조각도 다시 보내게 한다. 받는 쪽은 같은 조각을 두 번 넣지 않는다."""
        if not self.path.is_file():
            return
        with self._errors("저장소에 쓰지"), self._transaction() as db:
            if _has_table(db, "sendings"):
                db.execute(
                    "UPDATE sendings SET status = ?, batch_id = NULL, message = NULL "
                    "WHERE dataset = ?",
                    (PENDING, dataset.name),
                )

    def sending_counts(self) -> dict[str, dict[str, int]]:
        """데이터셋마다, 조각이 보내는 일의 어디에 있는지 센다. 이름은 답의 `status`와 같다."""
        if not self.path.is_file():
            return {}
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            status, join = "?", ""
            if _has_table(db, "sendings"):
                status = "COALESCE(s.status, ?)"
                join = "LEFT JOIN sendings s ON s.run_id = p.run_id AND s.piece_no = p.piece_no"
            query = (
                f"SELECT r.dataset, {status} AS state, COUNT(*) FROM pieces p "
                f"JOIN runs r ON r.run_id = p.run_id {join} GROUP BY r.dataset, state "
                "ORDER BY r.dataset"
            )
            counts: dict[str, dict[str, int]] = defaultdict(dict)
            for name, state, count in db.execute(query, (PENDING,)):
                counts[name][state] = count
            return dict(counts)

    def sent_as(self, statuses: Sequence[str], limit: int) -> list[tuple[str, Answer]]:
        """답이 `statuses` 가운데 하나인 조각을 나중에 받은 것부터 데이터셋 이름과 함께 읽는다."""
        if not self.path.is_file():
            return []
        with self._errors("저장소를 읽지"), closing(self._connect()) as db:
            if not _has_table(db, "sendings"):
                return []
            marks = ", ".join("?" * len(statuses))
            query = (
                "SELECT dataset, run_id, piece_no, status, batch_id, message FROM sendings "
                f"WHERE status IN ({marks}) ORDER BY collected_at DESC, piece_row DESC LIMIT ?"
            )
            return [(name, Answer(*rest)) for name, *rest in db.execute(query, (*statuses, limit))]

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

    def _connect_readonly(self) -> sqlite3.Connection:
        """저장소 파일을 읽기만 하게 연다. 파일이 바뀌지 않는다."""
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        return sqlite3.connect(uri, timeout=_LOCK_TIMEOUT, isolation_level=None, uri=True)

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


def _checked_cells(dataset: Dataset, rows: Sequence[Mapping[str, Any]]) -> list[_Cells]:
    """값을 글자로 바꾸고 열쇠를 확인한다.

    열쇠 칸이 비었으면 `LoadError`다. 행마다 열쇠가 다른 데이터셋이면 똑같이 겹친 행은 하나만
    남기고, 열쇠가 같은데 값이 다른 행이 있으면 `LoadError`다. 그대로 넣으면 행이 두 번
    들어가거나 사라지기 때문이다. 묶음으로 바꾸는 데이터셋이면 겹친 행도 모두 남긴다.
    """
    found: dict[tuple[str | None, ...], _Cells] = {}
    every: list[_Cells] = []
    names: dict[str, str] = {_fold_name(name): name for name in dataset.key}
    for row in rows:
        cells: _Cells = {}
        for name, value in row.items():
            canonical = names.setdefault(_fold_name(name), name)
            text = _text(value)
            if canonical in cells and cells[canonical] != text:
                raise LoadError(
                    f"{dataset.name}: 한 행에 대소문자만 다른 칸 이름이 서로 다른 값으로 있습니다."
                )
            cells[canonical] = text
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


def _prepare_table(
    db: sqlite3.Connection, dataset: Dataset, rows: Sequence[_Cells], origin: tuple[str, int]
) -> tuple[list[str], set[str]]:
    """받은 칸이 모두 있도록 표를 만들거나 열을 더한다.

    데이터 열의 이름과, 이번 조각에서 처음 생긴 열을 돌려준다. 처음 생긴 열은
    `dataset_columns`에 적어 둔다.
    """
    received = _first_names([name for row in rows for name in row])
    columns = _data_columns(db, dataset)
    if not columns:
        _create_table(db, dataset, received)
        added = {*dataset.key, *received}
    else:
        if not dataset.unique and _has_primary_key(db, dataset):
            _rebuild_table(db, dataset, columns)
        known = {_fold_name(name): name for name in _table_columns(db, dataset)}
        added = set()
        for name in (*received, _COLLECTED):
            folded = _fold_name(name)
            if folded not in known:
                db.execute(f"ALTER TABLE {_name(dataset.name)} ADD COLUMN {_name(name)} TEXT")
                known[folded] = name
                if name != _COLLECTED:
                    added.add(name)
    _record_columns(db, dataset, added, origin)
    return _data_columns(db, dataset), added


def _record_columns(
    db: sqlite3.Connection, dataset: Dataset, added: Collection[str], origin: tuple[str, int]
) -> None:
    """처음 생긴 열을 그 조각과 함께 적는다. 이미 적힌 열은 그대로 둔다."""
    if not added:
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS dataset_columns (dataset TEXT NOT NULL, "
        "column_name TEXT NOT NULL, run_id TEXT NOT NULL, piece_no INTEGER NOT NULL, "
        "PRIMARY KEY (dataset, column_name))"
    )
    db.executemany(
        "INSERT OR IGNORE INTO dataset_columns VALUES (?, ?, ?, ?)",
        [(dataset.name, name, *origin) for name in sorted(added)],
    )


def _column_history(db: sqlite3.Connection, dataset: Dataset) -> list[tuple[str, int]]:
    """열이 처음 생긴 조각의 차례. 적어 두기 전에 생긴 열은 없다."""
    if not _has_table(db, "dataset_columns"):
        return []
    query = (
        "SELECT c.column_name, p.rowid FROM dataset_columns c "
        "JOIN pieces p ON p.run_id = c.run_id AND p.piece_no = c.piece_no WHERE c.dataset = ?"
    )
    return [(name, int(row)) for name, row in db.execute(query, (dataset.name,))]


def _omitted_columns(
    db: sqlite3.Connection,
    history: Sequence[tuple[str, int]],
    added: Collection[str],
    saved_origin: tuple[str, int],
    cache: dict[tuple[str, int], int | None],
) -> set[str]:
    """옛 행을 저장한 뒤에 생긴 열. 옛 행에는 없던 칸이라 남길 때 뺀다."""
    omitted = set(added)
    if history:
        if saved_origin not in cache:
            query = "SELECT rowid FROM pieces WHERE run_id = ? AND piece_no = ?"
            found = db.execute(query, saved_origin).fetchone()
            cache[saved_origin] = None if found is None else int(found[0])
        saved_row = cache[saved_origin]
        if saved_row is not None:
            omitted.update(name for name, first in history if first > saved_row)
    return omitted


def _fold_name(name: str) -> str:
    """SQLite가 열 이름을 가릴 때처럼 ASCII 영문 대소문자를 접는다."""
    return name.translate(_ASCII_LOWER)


def _first_names(names: Sequence[str]) -> list[str]:
    """ASCII 대소문자만 다른 이름은 처음 나온 것만 남긴다."""
    seen: set[str] = set()
    kept: list[str] = []
    for name in names:
        folded = _fold_name(name)
        if folded not in seen:
            seen.add(folded)
            kept.append(name)
    return kept


def _canonical_cells(rows: Sequence[_Cells], columns: Sequence[str]) -> list[_Cells]:
    """행의 칸 이름을 표에 있는 칸 이름에 맞춘다."""
    names = {_fold_name(name): name for name in columns}
    return [
        {names.get(_fold_name(name), name): value for name, value in row.items()} for row in rows
    ]


def _create_table(db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str]) -> None:
    """데이터셋의 표를 만든다. 열쇠마다 한 행이면 열쇠를 기본 키로, 묶음이면 색인으로 둔다."""
    reserved = {_fold_name(name) for name in (*dataset.key, *_ORIGIN, _COLLECTED)}
    parts = [f"{_name(name)} TEXT NOT NULL" for name in dataset.key]
    parts += [f"{_name(name)} TEXT" for name in columns if _fold_name(name) not in reserved]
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
    added_columns: Collection[str],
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
    history = _column_history(db, dataset)
    piece_rows: dict[tuple[str, int], int | None] = {}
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
            saved_origin = (str(saved[len(columns)]), int(saved[len(columns) + 1]))
            omitted = _omitted_columns(db, history, added_columns, saved_origin, piece_rows)
            _keep_old(db, dataset, columns, saved[:-1], origin, omitted)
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
    added_columns: Collection[str],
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
    history = _column_history(db, dataset)
    piece_rows: dict[tuple[str, int], int | None] = {}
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
            saved_origin = (str(old[len(columns)]), int(old[len(columns) + 1]))
            omitted = _omitted_columns(db, history, added_columns, saved_origin, piece_rows)
            _keep_old(db, dataset, columns, old[:-2], origin, omitted)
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


def _json_value(alias: str, parameter: str) -> str:
    """JSON 행에서 이름이 `parameter`인 칸의 값을 꺼내는 SQL."""
    return f"(SELECT value FROM json_each({alias}.row) WHERE key = :{parameter})"


def _changed_rows(
    db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str], run_id: str, limit: int
) -> list[RowChange]:
    """열쇠마다 한 행인 데이터셋에서 수집이 바꾼 행을 열쇠 차례로 읽는다.

    옛 값은 그 수집이 처음 바꾼 값이고, 새 값은 그 수집이 마지막으로 쓴 값이다. 새 값은
    지금 표에 있거나, 뒤의 수집이 바꾸어 `replaced_rows`에 남은 것 가운데 하나다.
    """
    params: dict[str, object] = {"dataset": dataset.name, "run": run_id}
    keys = []
    for number, name in enumerate(dataset.key):
        params[f"key{number}"] = name
        keys.append(f"k{number}")
    old_keys = ", ".join(
        f"{_json_value('o', f'key{number}')} AS k{number}" for number in range(len(dataset.key))
    )
    new_keys = ", ".join(
        f"{_json_value('n', f'key{number}')} AS k{number}" for number in range(len(dataset.key))
    )
    table_keys = ", ".join(
        f"t.{_name(name)} AS k{number}" for number, name in enumerate(dataset.key)
    )
    match_old = " AND ".join(
        f"o.k{number} = t.{_name(name)}" for number, name in enumerate(dataset.key)
    )
    match_new = " AND ".join(
        f"o.k{number} = {_json_value('n', f'key{number}')}" for number in range(len(dataset.key))
    )
    match = " AND ".join(f"o.{key} = n.{key}" for key in keys)
    current = ", ".join(f":column{number}, t.{_name(name)}" for number, name in enumerate(columns))
    params.update({f"column{number}": name for number, name in enumerate(columns)})
    query = (
        "WITH old_rows AS ("
        f"SELECT row, {', '.join(keys)}, "
        f"ROW_NUMBER() OVER (PARTITION BY {', '.join(keys)} ORDER BY piece_row) AS rank "
        f"FROM (SELECT o.row AS row, {old_keys}, p.rowid AS piece_row "
        "FROM replaced_rows o JOIN pieces p "
        "ON p.run_id = o.replaced_by_run_id AND p.piece_no = o.replaced_by_piece_no "
        "WHERE o.dataset = :dataset AND o.replaced_by_run_id = :run AND o.run_id <> :run)"
        "), old_first AS (SELECT * FROM old_rows WHERE rank = 1), new_rows AS ("
        f"SELECT json_object({current}) AS row, {table_keys}, p.rowid AS piece_row "
        f"FROM {_name(dataset.name)} t JOIN pieces p "
        f"ON p.run_id = t.{_ORIGIN[0]} AND p.piece_no = t.{_ORIGIN[1]} "
        f"JOIN old_first o ON {match_old} WHERE t.{_ORIGIN[0]} = :run "
        "UNION ALL "
        f"SELECT n.row AS row, {new_keys}, p.rowid AS piece_row "
        "FROM replaced_rows n JOIN pieces p "
        "ON p.run_id = n.run_id AND p.piece_no = n.piece_no "
        f"JOIN old_first o ON {match_new} "
        "WHERE n.dataset = :dataset AND n.run_id = :run AND n.replaced_by_run_id <> :run"
        "), new_last AS ("
        f"SELECT row, {', '.join(keys)}, "
        f"ROW_NUMBER() OVER (PARTITION BY {', '.join(keys)} ORDER BY piece_row DESC) AS rank "
        "FROM new_rows"
        ") SELECT o.row, n.row FROM old_first o JOIN new_last n "
        f"ON n.rank = 1 AND {match} ORDER BY {', '.join(f'o.{key}' for key in keys)}"
    )
    found: list[RowChange] = []
    for old_text, new_text in db.execute(query, params):
        old: _Cells = json.loads(old_text)
        new: _Cells = json.loads(new_text)
        changed = tuple(
            ColumnChange(name, old[name], new.get(name))
            for name in columns
            if name not in dataset.key and name in old and old[name] != new.get(name)
        )
        if changed:
            found.append(RowChange({name: old.get(name) for name in dataset.key}, changed))
            if len(found) == limit:
                break
    return found


def _group_changes(
    db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str], run_id: str, limit: int
) -> tuple[list[_Cells], list[_Cells]]:
    """묶음 데이터셋에서 수집이 없앤 행과 새로 만든 행을 읽는다.

    없어진 행과 새로 생긴 행을 SQL에서 견주어, 똑같은 행끼리는 서로 지운다. 그래서 같은
    행을 없앴다가 다시 만든 수집은 변경으로 보이지 않는다.
    """
    params: dict[str, object] = {"dataset": dataset.name, "run": run_id}
    params.update({f"column{number}": name for number, name in enumerate(columns)})

    def kept(alias: str) -> str:
        """남긴 JSON 행을 지금 열에 맞춘 JSON으로 만드는 SQL."""
        pairs = ", ".join(
            f":column{number}, {_json_value(alias, f'column{number}')}"
            for number in range(len(columns))
        )
        return f"json_object({pairs})"

    current = ", ".join(f":column{number}, t.{_name(name)}" for number, name in enumerate(columns))
    query = (
        "SELECT row, SUM(delta) AS net FROM ("
        f"SELECT {kept('o')} AS row, -1 AS delta FROM replaced_rows o "
        "WHERE o.dataset = :dataset AND o.replaced_by_run_id = :run AND o.run_id <> :run "
        f"UNION ALL SELECT json_object({current}), 1 FROM {_name(dataset.name)} t "
        f"WHERE t.{_ORIGIN[0]} = :run "
        f"UNION ALL SELECT {kept('n')}, 1 FROM replaced_rows n "
        "WHERE n.dataset = :dataset AND n.run_id = :run AND n.replaced_by_run_id <> :run"
        ") GROUP BY row HAVING net <> 0 ORDER BY row"
    )
    added: list[_Cells] = []
    disappeared: list[_Cells] = []
    for text, net in db.execute(query, params):
        # 한쪽이 많아도 다른 쪽이 가려지지 않게 각각 `limit`개까지 담는다.
        side = added if net > 0 else disappeared
        copies = min(abs(int(net)), limit - len(side))
        if copies:
            side.extend([json.loads(text)] * copies)
        if len(added) == limit and len(disappeared) == limit:
            break
    return added, disappeared


def _keep_old(
    db: sqlite3.Connection,
    dataset: Dataset,
    columns: Sequence[str],
    saved: Sequence[Any],
    origin: tuple[str, int],
    omitted: Collection[str],
) -> None:
    """바꾸거나 뺄 행(데이터 칸 뒤에 그 행을 넣은 조각이 붙은 것)을 `replaced_rows`에 남긴다.

    옛 행을 저장한 뒤에 생긴 열은 그 행에 없던 칸이라 빼고 남긴다.
    """
    skip = set(omitted) - set(dataset.key)
    old = {name: value for name, value in zip(columns, saved, strict=False) if name not in skip}
    db.execute(
        "INSERT INTO replaced_rows VALUES (?, ?, ?, ?, ?, ?)",
        (dataset.name, _json(old), *saved[len(columns) :], *origin),
    )


#: 뒤에 바뀐 옛 행 — 열쇠의 값마다 (넣은 조각의 차례, 바꾼 조각의 차례, 행).
_LaterRows = dict[tuple[str | None, ...], list[tuple[int, int, _Cells]]]


def _prepare_sending(db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str]) -> None:
    """보내는 데 쓰는 표와 색인을 만들고, 새로 저장한 조각을 보낼 목록에 더한다."""
    for statement in _SENDING_SCHEMA:
        db.execute(statement)
    if columns:
        index = _name(f"{dataset.name}__origin")
        db.execute(
            f"CREATE INDEX IF NOT EXISTS {index} ON {_name(dataset.name)} ({_names(_ORIGIN)})"
        )
    # `pieces`의 차례는 늘 커지므로, 목록에 있는 것보다 뒤의 조각만 보면 된다.
    db.execute(
        "INSERT INTO sendings (run_id, piece_no, dataset, collected_at, piece_row, status) "
        "SELECT p.run_id, p.piece_no, r.dataset, p.collected_at, p.rowid, ? "
        "FROM pieces p JOIN runs r ON r.run_id = p.run_id WHERE r.dataset = ? AND p.rowid > "
        "(SELECT COALESCE(MAX(piece_row), 0) FROM sendings WHERE dataset = ?)",
        (PENDING, dataset.name, dataset.name),
    )


#: 보낼 차례대로 고른 조각. 조건은 색인 `sendings_left`와 같아야 한다.
_LEFT = (
    "FROM sendings WHERE dataset = ? AND status IN ('pending', 'waiting') "
    "ORDER BY collected_at, piece_row LIMIT ?"
)


def _is_unconfirmed(db: sqlite3.Connection, dataset: Dataset) -> bool:
    """받는 쪽이 이 데이터셋의 모양을 아직 확인하지 않았을 수 있는지 본다."""
    first = db.execute(f"SELECT status {_LEFT}", (dataset.name, 1)).fetchone()
    if first is not None and first[0] == WAITING:
        return True
    query = "SELECT 1 FROM sendings WHERE dataset = ? AND status = 'loaded' LIMIT 1"
    return db.execute(query, (dataset.name,)).fetchone() is None


def _freeze_columns(
    db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str], limit: int
) -> list[tuple[Any, ...]]:
    """앞에서부터 `limit`개의 조각을 고르고, 처음 보내는 조각이면 지금의 열을 적어 둔다."""
    pieces = db.execute(f"SELECT run_id, piece_no {_LEFT}", (dataset.name, limit)).fetchall()
    db.executemany(
        "UPDATE sendings SET columns = ? WHERE run_id = ? AND piece_no = ? AND columns IS NULL",
        [(json.dumps(columns, ensure_ascii=False), *piece) for piece in pieces],
    )
    query = (
        "SELECT s.run_id, s.piece_no, s.collected_at, s.piece_row, s.columns, p.conditions "
        "FROM sendings s JOIN pieces p ON p.run_id = s.run_id AND p.piece_no = s.piece_no "
        "WHERE s.run_id = ? AND s.piece_no = ?"
    )
    return [db.execute(query, piece).fetchone() for piece in pieces]


def _rows_of_piece(
    db: sqlite3.Connection, dataset: Dataset, columns: Sequence[str], piece: tuple[str, int]
) -> list[_Cells]:
    """조각이 넣은 행. 그 뒤에 다른 조각이 바꾼 것도 그 조각이 넣은 값으로 돌려준다."""
    query = (
        f"SELECT {_names(columns)} FROM {_name(dataset.name)} "
        f"WHERE {_ORIGIN[0]} = ? AND {_ORIGIN[1]} = ?"
    )
    rows = [dict(zip(columns, row, strict=True)) for row in db.execute(query, piece)]
    query = "SELECT row FROM replaced_rows WHERE dataset = ? AND run_id = ? AND piece_no = ?"
    rows += [_only(text, columns) for (text,) in db.execute(query, (dataset.name, *piece))]
    return rows


def _groups_of_piece(
    db: sqlite3.Connection,
    dataset: Dataset,
    columns: Sequence[str],
    piece: tuple[str, int],
    piece_row: int,
    later: _LaterRows,
) -> list[_Cells]:
    """조각이 바꾼 묶음마다, 조각을 저장한 바로 뒤에 있던 행을 모두 돌려준다."""
    table = _name(dataset.name)
    query = (
        f"SELECT DISTINCT {_names(dataset.key)} FROM {table} "
        f"WHERE {_ORIGIN[0]} = ? AND {_ORIGIN[1]} = ?"
    )
    keys = set(db.execute(query, piece))
    query = (
        "SELECT row FROM replaced_rows WHERE dataset = ? AND run_id = ? AND piece_no = ? "
        "UNION ALL SELECT row FROM replaced_rows "
        "WHERE dataset = ? AND replaced_by_run_id = ? AND replaced_by_piece_no = ?"
    )
    for (text,) in db.execute(query, (dataset.name, *piece, dataset.name, *piece)):
        row = json.loads(text)
        keys.add(tuple(row.get(name) for name in dataset.key))
    where = " AND ".join(f"d.{_name(name)} = ?" for name in dataset.key)
    query = (
        f"SELECT {', '.join(f'd.{_name(name)}' for name in columns)} FROM {table} d "
        f"JOIN pieces p ON p.run_id = d.{_ORIGIN[0]} AND p.piece_no = d.{_ORIGIN[1]} "
        f"WHERE {where} AND p.rowid <= ?"
    )
    rows = []
    for key in keys:
        found = db.execute(query, (*key, piece_row))
        rows += [dict(zip(columns, row, strict=True)) for row in found]
        rows += [
            {name: row.get(name) for name in columns}
            for added, replaced, row in later.get(key, ())
            if added <= piece_row < replaced
        ]
    return rows


def _replaced_after(db: sqlite3.Connection, dataset: Dataset, piece_row: int) -> _LaterRows:
    """`piece_row`번째 조각보다 뒤의 조각이 바꾸거나 뺀 행을 열쇠의 값마다 모은다."""
    query = (
        "SELECT a.rowid, b.rowid, o.row FROM pieces b "
        "JOIN replaced_rows o ON o.dataset = ? AND o.replaced_by_run_id = b.run_id "
        "AND o.replaced_by_piece_no = b.piece_no "
        "JOIN pieces a ON a.run_id = o.run_id AND a.piece_no = o.piece_no WHERE b.rowid > ?"
    )
    found: _LaterRows = defaultdict(list)
    for added, replaced, text in db.execute(query, (dataset.name, piece_row)):
        row = json.loads(text)
        found[tuple(row.get(name) for name in dataset.key)].append((added, replaced, row))
    return found


def _only(text: str, columns: Sequence[str]) -> _Cells:
    """JSON으로 남긴 옛 행에서 정한 열만 꺼낸다."""
    row = json.loads(text)
    return {name: row.get(name) for name in columns}


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    """저장소에 그런 표가 있는지 본다."""
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    return db.execute(query, (name,)).fetchone() is not None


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
