"""저장소 테스트 — 두 번 들어가지 않기, 한 번에 저장하기, 바뀐 값, CSV로 내보내기."""

from __future__ import annotations

import csv
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest.datasets import Dataset
from automaticrest.load import DataStore, Loaded, LoadError, RunInUseError

SALES = Dataset("sales", "worldbank", key=("shop", "day"))
#: 조각을 받기 시작한 시각.
START = datetime(2026, 12, 24, 9, 0, tzinfo=timezone(timedelta(hours=9)))


def _row(shop: str = "00126380", day: str = "1", amount: object = 10) -> dict[str, Any]:
    return {"shop": shop, "day": day, "amount": amount}


def _load(rows: list[dict[str, Any]], run_id: str = "run_1", minute: int = 0) -> Loaded:
    """조각 하나짜리 수집을 저장한다. `minute`은 받기 시작한 시각이다."""
    store = DataStore()
    store.start_run(SALES, run_id, {"year": 2024}, 1)
    started = START + timedelta(minutes=minute)
    return store.load_piece(SALES, run_id, 1, {"month": 1}, rows, collected_at=started)


def _query(sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(DataStore().path)) as db:
        return db.execute(sql).fetchall()


def test_the_store_is_one_file_in_the_data_folder(fresh_home: Path) -> None:
    _load([_row()])
    path = fresh_home / "data" / "data.sqlite3"
    assert DataStore().path == path
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows의 권한은 폴더를 따른다")
def test_the_file_is_only_for_my_account() -> None:
    _load([_row()])
    assert DataStore().path.stat().st_mode & 0o777 == 0o600


def test_values_are_kept_as_the_received_text() -> None:
    big = 2**70
    rows = [
        _row(day="1", amount=big),
        _row(day="2", amount="0.10"),
        _row(day="3", amount=None),
        _row(day="4", amount=""),
        _row(day="5", amount="가\ud800"),
    ]
    assert _load(rows) == Loaded(received=5, added=5)
    assert _query("SELECT shop, amount FROM sales ORDER BY day") == [
        ("00126380", str(big)),
        ("00126380", "0.10"),
        ("00126380", None),
        ("00126380", ""),
        ("00126380", "가\ufffd"),
    ]


def test_loading_the_same_rows_again_adds_nothing() -> None:
    rows = [_row(day="1"), _row(day="2", amount=None)]
    _load(rows)
    columns = "shop, day, amount, _run_id, _piece_no"
    before = _query(f"SELECT {columns} FROM sales")
    assert _load(rows, "run_2", minute=1) == Loaded(received=2, unchanged=2)
    assert _query(f"SELECT {columns} FROM sales") == before
    assert _query("SELECT * FROM replaced_rows") == []


def test_a_changed_value_replaces_the_row_and_the_old_one_is_kept() -> None:
    _load([_row(day="1", amount=10), _row(day="2", amount=20)])
    changed = [_row(day="1", amount=None), _row(day="2", amount=20), _row(day="3", amount=30)]
    assert _load(changed, "run_2") == Loaded(received=3, added=1, changed=1, unchanged=1)
    assert _query("SELECT day, amount, _run_id, _piece_no FROM sales ORDER BY day") == [
        ("1", None, "run_2", 1),
        ("2", "20", "run_1", 1),
        ("3", "30", "run_2", 1),
    ]
    assert _query("SELECT * FROM replaced_rows") == [
        ("sales", '{"shop": "00126380", "day": "1", "amount": "10"}', "run_1", 1, "run_2", 1)
    ]


def test_runs_and_finished_pieces_are_recorded() -> None:
    _load([_row()])
    ((run_id, dataset, conditions, count, started),) = _query("SELECT * FROM runs")
    assert (run_id, dataset, conditions, count) == ("run_1", "sales", '{"year": 2024}', 1)
    ((*piece, collected, received, added, changed, unchanged),) = _query("SELECT * FROM pieces")
    assert piece == ["run_1", 1, '{"month": 1}']
    assert (received, added, changed, unchanged) == (1, 1, 0, 0)
    assert started.endswith("+00:00")
    assert collected == "2026-12-24T00:00:00.000+00:00"


def test_an_empty_piece_is_finished_without_a_table() -> None:
    assert _load([]) == Loaded()
    assert _query("SELECT run_id, piece_no, received FROM pieces") == [("run_1", 1, 0)]
    with pytest.raises(LoadError, match="데이터가 없습니다"):
        DataStore().export_csv(SALES, Path("없음.csv"))


def test_an_empty_piece_does_not_remove_saved_rows() -> None:
    _load([_row()])
    assert _load([], "run_2") == Loaded()
    assert len(_query("SELECT * FROM sales")) == 1


def test_a_repeated_row_is_stored_once() -> None:
    assert _load([_row(), _row()]) == Loaded(received=2, added=1, unchanged=1)
    assert len(_query("SELECT * FROM sales")) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [_row(), _row(amount=11)],
        [_row(), {"shop": "00126380", "amount": 1}],
        [_row(), _row(day="2") | {"shop": None}],
    ],
    ids=["같은 열쇠의 다른 값", "없는 열쇠 칸", "빈 열쇠 칸"],
)
def test_a_piece_with_a_wrong_key_is_not_stored(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(LoadError):
        _load(rows)
    assert _query("SELECT name FROM sqlite_master WHERE name = 'sales'") == []
    assert _query("SELECT * FROM pieces") == []


def test_new_columns_are_added_to_the_table() -> None:
    _load([_row(day="1")])
    wider = {**_row(day="2"), 'no"te': "글"}
    assert _load([wider], "run_2") == Loaded(received=1, added=1)
    assert _query('SELECT day, "no""te" FROM sales ORDER BY day') == [("1", None), ("2", "글")]


def test_rows_and_the_finished_mark_are_stored_together() -> None:
    _load([_row(day="1", amount=10)])
    with closing(sqlite3.connect(DataStore().path)) as db:
        db.execute(
            "CREATE TRIGGER refuse BEFORE INSERT ON pieces BEGIN SELECT RAISE(ABORT, '거절'); END"
        )
    # 행을 다 넣은 뒤 끝남 표시에서 실패한다.
    with pytest.raises(LoadError, match="거절"):
        _load([_row(day="1", amount=11), _row(day="2")], "run_2", minute=1)
    assert _query("SELECT day, amount FROM sales") == [("1", "10")]
    assert _query("SELECT * FROM replaced_rows") == []


def test_a_finished_piece_is_not_stored_again() -> None:
    _load([_row(day="1", amount=10)])
    with pytest.raises(LoadError, match="이미 저장했습니다"):
        DataStore().load_piece(SALES, "run_1", 1, {}, [_row(amount=11)], collected_at=START)
    assert _query("SELECT day, amount FROM sales") == [("1", "10")]


def test_a_value_received_earlier_does_not_replace_a_later_one() -> None:
    _load([_row(day="1", amount=10), _row(day="2", amount=20)])
    # 받기 시작한 차례는 run_2, run_3인데 저장은 거꾸로 한다. 2일의 값은 둘 다 그대로 확인했다.
    later = [_row(day="1", amount=12), _row(day="2", amount=20)]
    assert _load(later, "run_3", minute=2) == Loaded(received=2, changed=1, unchanged=1)
    earlier = [_row(day="1", amount=11), _row(day="2", amount=19), _row(day="3", amount=30)]
    assert _load(earlier, "run_2", minute=1) == Loaded(received=3, added=1, unchanged=2)
    assert _query("SELECT day, amount, _run_id FROM sales ORDER BY day") == [
        ("1", "12", "run_3"),
        ("2", "20", "run_1"),
        ("3", "30", "run_2"),
    ]
    assert _query("SELECT replaced_by_run_id FROM replaced_rows") == [("run_3",)]
    assert _load(earlier, "run_4", minute=3) == Loaded(received=3, changed=2, unchanged=1)


def test_a_value_from_a_wrong_clock_can_still_be_replaced() -> None:
    """시계가 앞서 있을 때 저장한 값도, 시계를 고친 뒤 받은 새 값으로 바뀐다."""
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    DataStore().start_run(SALES, "run_1", {}, 1)
    DataStore().load_piece(SALES, "run_1", 1, {}, [_row(amount=10)], collected_at=tomorrow)
    assert _load([_row(amount=11)], "run_2") == Loaded(received=1, changed=1)


def test_a_table_without_the_collected_time_is_still_used() -> None:
    _load([_row(day="1", amount=10)])
    with closing(sqlite3.connect(DataStore().path)) as db:
        db.execute("ALTER TABLE sales DROP COLUMN _collected_at")
    assert _load([_row(day="1", amount=11)], "run_2") == Loaded(received=1, changed=1)
    assert [list(row) for row in DataStore().rows(SALES)] == [["shop", "day", "amount"]]
    assert _load([_row(day="1", amount=9)], "run_3", minute=-1) == Loaded(received=1, unchanged=1)


def test_a_program_that_stops_while_storing_leaves_nothing() -> None:
    _load([_row(day="1", amount=10)])
    code = (
        "import os\n"
        "from datetime import datetime, timezone\n"
        "from automaticrest import load\n"
        "from automaticrest.datasets import Dataset\n"
        "real = load._upsert\n"
        "def stop(*args):\n"
        "    real(*args)\n"
        "    os._exit(7)\n"
        "load._upsert = stop\n"
        "sales = Dataset('sales', 'worldbank', key=('shop', 'day'))\n"
        "rows = [{'shop': '00126380', 'day': str(day), 'amount': 5} for day in range(20000)]\n"
        "store = load.DataStore()\n"
        "store.start_run(sales, 'run_2', {}, 1)\n"
        "started = datetime.now(timezone.utc)\n"
        "store.load_piece(sales, 'run_2', 1, {}, rows, collected_at=started)\n"
    )
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 7
    assert _query("SELECT day, amount FROM sales") == [("1", "10")]
    assert _query("SELECT run_id FROM pieces") == [("run_1",)]
    assert _query("SELECT run_id FROM runs") == [("run_1",), ("run_2",)]


def test_programs_can_store_at_the_same_time() -> None:
    code = (
        "import sys\n"
        "from datetime import datetime, timezone\n"
        "from automaticrest.datasets import Dataset\n"
        "from automaticrest.load import DataStore\n"
        "sales = Dataset('sales', 'worldbank', key=('shop', 'day'))\n"
        "rows = [{'shop': '1', 'day': str(day), 'amount': day} for day in range(50)]\n"
        "store = DataStore()\n"
        "store.start_run(sales, sys.argv[1], {}, 10)\n"
        "for number in range(10):\n"
        "    started = datetime.now(timezone.utc)\n"
        "    store.load_piece(sales, sys.argv[1], number, {}, rows, collected_at=started)\n"
    )
    programs = [subprocess.Popen([sys.executable, "-c", code, f"run_{n}"]) for n in range(4)]
    assert [program.wait(timeout=60) for program in programs] == [0, 0, 0, 0]
    assert _query("SELECT COUNT(*) FROM sales") == [(50,)]
    assert _query("SELECT COUNT(*), SUM(added), SUM(changed) FROM pieces") == [(40, 50, 0)]


def test_export_writes_the_data_in_key_order(tmp_path: Path) -> None:
    _load([_row(day="2", amount="=1+1"), _row(day="1", amount=None), _row(shop="00000001")])
    path = tmp_path / "out" / "sales.csv"
    assert DataStore().export_csv(SALES, path) == path
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["shop", "day", "amount"],
            ["00000001", "1", "10"],
            ["00126380", "1", ""],
            ["00126380", "2", "'=1+1"],
        ]


def test_export_without_data_is_an_error(fresh_home: Path, tmp_path: Path) -> None:
    with pytest.raises(LoadError, match="sales 데이터가 없습니다"):
        DataStore().export_csv(SALES, tmp_path / "sales.csv")
    assert not fresh_home.exists()
    assert not (tmp_path / "sales.csv").exists()


def test_a_broken_file_is_reported_and_kept() -> None:
    path = DataStore().path
    path.parent.mkdir(parents=True)
    broken = b"not a database" * 100
    path.write_bytes(broken)
    with pytest.raises(LoadError, match="쓰지 못했습니다"):
        _load([_row()])
    with pytest.raises(LoadError, match="읽지 못했습니다"):
        DataStore().export_csv(SALES, Path("없음.csv"))
    assert path.read_bytes() == broken


def test_a_folder_that_cannot_be_made_is_reported(fresh_home: Path) -> None:
    fresh_home.mkdir(parents=True)
    (fresh_home / "data").write_text("")
    with pytest.raises(LoadError, match="쓰지 못했습니다"):
        _load([_row()])


TRADES = Dataset("trades", "worldbank", key=("region",), unique=False)


def _trades(rows: list[tuple[str, object]], run_id: str, minute: int = 0) -> Loaded:
    """묶음으로 바꾸는 데이터셋의 조각 하나를 저장한다. `minute`은 받기 시작한 시각이다."""
    store = DataStore()
    store.start_run(TRADES, run_id, {}, 1)
    received = [{"region": region, "price": price} for region, price in rows]
    started = START + timedelta(minutes=minute)
    return store.load_piece(TRADES, run_id, 1, {}, received, collected_at=started)


def test_equal_rows_of_a_group_are_all_kept() -> None:
    rows: list[tuple[str, object]] = [("a", 10), ("a", 10), ("a", 20)]
    assert _trades(rows, "run_1") == Loaded(received=3, added=3)
    assert _trades(rows, "run_2") == Loaded(received=3, unchanged=3)
    assert _query("SELECT price, _run_id FROM trades ORDER BY price") == [
        ("10", "run_1"),
        ("10", "run_1"),
        ("20", "run_1"),
    ]
    assert _query("SELECT * FROM replaced_rows") == []


def test_a_group_becomes_what_was_received_last() -> None:
    _trades([("a", 10), ("a", 10), ("a", 20), ("b", 5)], "run_1")
    loaded = _trades([("a", 10), ("a", 30)], "run_2")
    assert loaded == Loaded(received=2, changed=1, unchanged=1, removed=1)
    assert _query("SELECT region, price, _run_id FROM trades ORDER BY region, price") == [
        ("a", "10", "run_1"),
        ("a", "30", "run_2"),
        ("b", "5", "run_1"),
    ]
    old = _query("SELECT row, run_id, replaced_by_run_id FROM replaced_rows ORDER BY row")
    assert old == [
        ('{"region": "a", "price": "10"}', "run_1", "run_2"),
        ('{"region": "a", "price": "20"}', "run_1", "run_2"),
    ]


def test_a_group_received_earlier_does_not_replace_a_later_one() -> None:
    _trades([("a", 10), ("a", 20)], "run_1")
    # 나중에 받기 시작한 run_3에서는 20이 없어졌다. 남은 행이 그대로여도 되살리지 않는다.
    assert _trades([("a", 10)], "run_3", minute=2) == Loaded(received=1, unchanged=1, removed=1)
    earlier: list[tuple[str, object]] = [("a", 10), ("a", 20), ("b", 5)]
    assert _trades(earlier, "run_2", minute=1) == Loaded(received=3, added=1, unchanged=2)
    assert _query("SELECT region, price, _run_id FROM trades ORDER BY region") == [
        ("a", "10", "run_1"),
        ("b", "5", "run_2"),
    ]


def test_a_table_of_single_rows_becomes_a_table_of_groups() -> None:
    single = Dataset("trades", "worldbank", key=("region",))
    store = DataStore()
    store.start_run(single, "run_1", {}, 1)
    rows = [{"region": region, "price": price} for region, price in (("b", 5), ("a", 10))]
    store.load_piece(single, "run_1", 1, {}, rows, collected_at=START)
    before = _query("SELECT region, price, _run_id, _piece_no, _collected_at FROM trades")
    # 받은 것이 없으면 표를 건드리지 않는다.
    assert _trades([], "run_2") == Loaded()
    assert _query("SELECT 1 FROM pragma_table_info('trades') WHERE pk > 0") == [(1,)]
    assert _trades([("c", 1), ("c", 2)], "run_3") == Loaded(received=2, added=2)
    after = _query("SELECT region, price, _run_id, _piece_no, _collected_at FROM trades")
    assert after[:2] == before
    assert _trades([("a", 10), ("a", 20)], "run_4") == Loaded(received=2, added=1, unchanged=1)
    tables = _query("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'trades%'")
    assert tables == [("trades",)]
    assert _query("SELECT * FROM replaced_rows") == []


def test_an_empty_answer_does_not_remove_a_group() -> None:
    _trades([("a", 10)], "run_1")
    assert _trades([], "run_2") == Loaded()
    assert _query("SELECT price FROM trades") == [("10",)]


def test_a_group_needs_its_key() -> None:
    store = DataStore()
    store.start_run(TRADES, "run_1", {}, 1)
    with pytest.raises(LoadError, match="region"):
        store.load_piece(TRADES, "run_1", 1, {}, [{"price": 1}], collected_at=START)
    assert _query("SELECT * FROM pieces") == []


def test_a_group_and_the_finished_mark_are_stored_together() -> None:
    _trades([("a", 10)], "run_1")
    store = DataStore()
    store.start_run(TRADES, "run_2", {}, 1)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("DROP TABLE replaced_rows")
    with pytest.raises(LoadError):
        rows = [{"region": "a", "price": 20}]
        store.load_piece(TRADES, "run_2", 1, {}, rows, collected_at=START)
    assert _query("SELECT price FROM trades") == [("10",)]
    assert _query("SELECT run_id FROM pieces") == [("run_1",)]


def test_rows_are_read_in_key_order_up_to_a_limit() -> None:
    _load([_row(day="2"), _row(day="1"), _row(day="3")])
    assert [row["day"] for row in DataStore().rows(SALES, 2)] == ["1", "2"]
    assert len(DataStore().rows(SALES)) == 3


def test_runs_show_the_last_one_first() -> None:
    assert DataStore().runs(10) == []
    _load([_row()], "run_1")
    DataStore().start_run(SALES, "run_2", {"year": 2025}, 3)
    last, first = DataStore().runs(10)
    assert (last.run_id, last.conditions, last.pieces_done, last.piece_count) == (
        "run_2",
        {"year": 2025},
        0,
        3,
    )
    assert (first.run_id, first.pieces_done, first.loaded) == (
        "run_1",
        1,
        Loaded(received=1, added=1),
    )
    assert [record.run_id for record in DataStore().runs(1)] == ["run_2"]


def test_an_unfinished_run_can_be_found() -> None:
    store = DataStore()
    assert (store.run("run_1"), store.last_unfinished()) == (None, None)
    _load([_row()], "run_1")
    assert store.last_unfinished() is None
    for run_id in ("run_2", "run_3"):
        store.start_run(SALES, run_id, {}, 2)
        store.load_piece(SALES, run_id, 1, {"month": 1}, [_row()], collected_at=START)
    store.load_piece(SALES, "run_3", 2, {"month": 2}, [], collected_at=START)
    found = store.last_unfinished()
    assert found is not None
    assert (found.run_id, found.pieces_done, found.piece_count) == ("run_2", 1, 2)
    assert store.run("run_2") == found
    assert store.run("run_4") is None
    assert store.finished_pieces("run_3") == {1: {"month": 1}, 2: {"month": 2}}


def test_a_running_run_is_not_the_last_unfinished_one(fresh_home: Path) -> None:
    store = DataStore()
    for run_id in ("run_1", "run_2"):
        store.start_run(SALES, run_id, {}, 2)
    with store.running("run_2"):
        found = DataStore().last_unfinished()
        assert found is not None
        assert found.run_id == "run_1"
        with DataStore().running("run_1"):
            assert store.last_unfinished() is None
        with pytest.raises(RunInUseError, match="run_2"), DataStore().running("run_2"):
            pass
    found = store.last_unfinished()
    assert found is not None
    assert found.run_id == "run_2"
    assert list((fresh_home / "data" / "locks").iterdir()) == []


def test_a_run_that_failed_is_not_running() -> None:
    store = DataStore()
    store.start_run(SALES, "run_1", {}, 1)
    with pytest.raises(KeyboardInterrupt), store.running("run_1"):
        raise KeyboardInterrupt
    assert store.last_unfinished() is not None
    with store.running("run_1"):
        assert store.last_unfinished() is None


def test_a_killed_program_does_not_keep_its_run() -> None:
    store = DataStore()
    store.start_run(SALES, "run_1", {}, 1)
    code = """
import time
from automaticrest.load import DataStore
with DataStore().running("run_1"):
    print("running", flush=True)
    time.sleep(60)
"""
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) as program:
        assert program.stdout is not None
        assert program.stdout.readline().strip() == b"running"
        assert store.last_unfinished() is None
        with pytest.raises(RunInUseError), store.running("run_1"):
            pass
        program.kill()
    assert store.last_unfinished() is not None
    with store.running("run_1"):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="Windows의 권한은 폴더를 따른다")
def test_the_lock_is_only_for_my_account(fresh_home: Path) -> None:
    with DataStore().running("run_1"):
        (path,) = (fresh_home / "data" / "locks").iterdir()
        assert (path.name, path.stat().st_size) == ("run_1", 0)
        assert path.stat().st_mode & 0o777 == 0o600


def test_a_lock_that_cannot_be_made_is_an_error(fresh_home: Path) -> None:
    locks = fresh_home / "data" / "locks"
    locks.parent.mkdir(parents=True)
    locks.write_text("")
    with pytest.raises(LoadError, match="쓰지 못했습니다"), DataStore().running("run_1"):
        pass
    locks.unlink()
    locks.mkdir()
    (locks / "run_1").write_bytes(b"not a database" * 100)
    with pytest.raises(LoadError, match="DatabaseError"), DataStore().running("run_1"):
        pass
