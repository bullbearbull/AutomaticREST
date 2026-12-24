"""저장소 테스트 — 두 번 들어가지 않기, 한 번에 저장하기, 바뀐 값, CSV로 내보내기."""

from __future__ import annotations

import csv
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from automaticrest.datasets import Dataset
from automaticrest.load import DataStore, Loaded, LoadError

SALES = Dataset("sales", "worldbank", key=("shop", "day"))


def _row(shop: str = "00126380", day: str = "1", amount: object = 10) -> dict[str, Any]:
    return {"shop": shop, "day": day, "amount": amount}


def _load(rows: list[dict[str, Any]], run_id: str = "run_1") -> Loaded:
    """조각 하나짜리 수집을 저장한다."""
    store = DataStore()
    store.start_run(SALES, run_id, {"year": 2024}, 1)
    return store.load_piece(SALES, run_id, 1, {"month": 1}, rows)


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
    before = _query("SELECT * FROM sales")
    assert _load(rows, "run_2") == Loaded(received=2, unchanged=2)
    assert _query("SELECT * FROM sales") == before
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
    assert started <= collected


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
    store = DataStore()
    # 같은 번호의 조각은 이미 끝났으므로, 행을 다 넣은 뒤 끝남 표시에서 실패한다.
    with pytest.raises(LoadError):
        store.load_piece(SALES, "run_1", 1, {}, [_row(day="1", amount=11), _row(day="2")])
    assert _query("SELECT day, amount FROM sales") == [("1", "10")]
    assert _query("SELECT * FROM replaced_rows") == []


def test_a_program_that_stops_while_storing_leaves_nothing() -> None:
    _load([_row(day="1", amount=10)])
    code = (
        "import os\n"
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
        "store.load_piece(sales, 'run_2', 1, {}, rows)\n"
    )
    assert subprocess.run([sys.executable, "-c", code], timeout=60).returncode == 7
    assert _query("SELECT day, amount FROM sales") == [("1", "10")]
    assert _query("SELECT run_id FROM pieces") == [("run_1",)]
    assert _query("SELECT run_id FROM runs") == [("run_1",), ("run_2",)]


def test_programs_can_store_at_the_same_time() -> None:
    code = (
        "import sys\n"
        "from automaticrest.datasets import Dataset\n"
        "from automaticrest.load import DataStore\n"
        "sales = Dataset('sales', 'worldbank', key=('shop', 'day'))\n"
        "rows = [{'shop': '1', 'day': str(day), 'amount': day} for day in range(50)]\n"
        "store = DataStore()\n"
        "store.start_run(sales, sys.argv[1], {}, 10)\n"
        "for number in range(10): store.load_piece(sales, sys.argv[1], number, {}, rows)\n"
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


def _trades(rows: list[tuple[str, object]], run_id: str) -> Loaded:
    """묶음으로 바꾸는 데이터셋의 조각 하나를 저장한다."""
    store = DataStore()
    store.start_run(TRADES, run_id, {}, 1)
    received = [{"region": region, "price": price} for region, price in rows]
    return store.load_piece(TRADES, run_id, 1, {}, received)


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


def test_an_empty_answer_does_not_remove_a_group() -> None:
    _trades([("a", 10)], "run_1")
    assert _trades([], "run_2") == Loaded()
    assert _query("SELECT price FROM trades") == [("10",)]


def test_a_group_needs_its_key() -> None:
    store = DataStore()
    store.start_run(TRADES, "run_1", {}, 1)
    with pytest.raises(LoadError, match="region"):
        store.load_piece(TRADES, "run_1", 1, {}, [{"price": 1}])
    assert _query("SELECT * FROM pieces") == []


def test_a_group_and_the_finished_mark_are_stored_together() -> None:
    _trades([("a", 10)], "run_1")
    store = DataStore()
    store.start_run(TRADES, "run_2", {}, 1)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("DROP TABLE replaced_rows")
    with pytest.raises(LoadError):
        store.load_piece(TRADES, "run_2", 1, {}, [{"region": "a", "price": 20}])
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
