"""변경 내용 테스트 — 수집이 바꾼 행, 없어진 행, 새로 생긴 행을 본다."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from automaticrest import cli
from automaticrest.catalog import CATALOG
from automaticrest.cli import main
from automaticrest.datasets import Dataset
from automaticrest.load import ColumnChange, DataStore, Loaded, LoadError, RowChange

SALES = Dataset("sales", "worldbank", key=("shop", "day"))
TRADES = Dataset("trades", "worldbank", key=("region",), unique=False)
#: 조각을 받기 시작한 시각.
START = datetime(2026, 12, 24, 9, 0, tzinfo=timezone(timedelta(hours=9)))


def _load(
    dataset: Dataset,
    run_id: str,
    pieces: list[list[dict[str, Any]]],
    minute: int = 0,
) -> None:
    """조각이 여럿인 수집을 저장한다. `minute`은 첫 조각을 받기 시작한 시각이다."""
    store = DataStore()
    store.start_run(dataset, run_id, {}, len(pieces))
    for number, rows in enumerate(pieces, start=1):
        started = START + timedelta(minutes=minute + number)
        store.load_piece(dataset, run_id, number, {}, rows, collected_at=started)


def _sale(day: str, amount: object, **rest: Any) -> dict[str, Any]:
    return {"shop": "가게", "day": day, "amount": amount, **rest}


def _trade(price: object) -> dict[str, Any]:
    return {"region": "서울", "price": price}


def test_a_changed_row_shows_the_old_and_new_value() -> None:
    _load(SALES, "run_1", [[_sale("1", 10), _sale("2", 20)]])
    _load(SALES, "run_2", [[_sale("1", 11), _sale("2", 20), _sale("3", 30)]], minute=10)
    _load(SALES, "run_3", [[_sale("1", 12)]], minute=20)

    # 옛 수집의 새 값은 오늘 값이 아니라 그 수집이 쓴 값이다. 새로 생긴 행은 보이지 않는다.
    found = DataStore().changes(SALES, "run_2")
    assert found.run_id == "run_2"
    assert found.changed == [
        RowChange({"shop": "가게", "day": "1"}, (ColumnChange("amount", "10", "11"),))
    ]
    assert found.added == found.disappeared == []

    latest = DataStore().changes(SALES)
    assert latest.run_id == "run_3"
    assert latest.changed[0].columns == (ColumnChange("amount", "11", "12"),)


def test_a_row_changed_twice_in_one_run_shows_the_first_old_and_last_new() -> None:
    _load(SALES, "run_1", [[_sale("1", 10), _sale("2", 20)]])
    pieces = [[_sale("1", 11), _sale("2", 21)], [_sale("1", 10), _sale("2", 22)]]
    _load(SALES, "run_2", pieces, minute=10)

    # 1일은 처음 값으로 돌아와 변경이 아니고, 2일은 첫 옛 값과 마지막 새 값만 보인다.
    assert DataStore().changes(SALES, "run_2").changed == [
        RowChange({"shop": "가게", "day": "2"}, (ColumnChange("amount", "20", "22"),))
    ]


def test_a_column_that_did_not_exist_before_is_not_a_change() -> None:
    _load(SALES, "run_1", [[_sale("1", 10)]])
    _load(SALES, "run_2", [[_sale("1", 11, note="새 칸")]], minute=10)
    assert DataStore().changes(SALES, "run_2").changed[0].columns == (
        ColumnChange("amount", "10", "11"),
    )


def test_a_column_added_between_saving_and_changing_is_not_a_change() -> None:
    _load(SALES, "run_1", [[_sale("1", 10)]])
    # 다른 행을 받으며 새 열이 생기고, 옛 행은 그 뒤에야 바뀐다.
    _load(SALES, "run_2", [[_sale("2", 20, note="새 칸")]], minute=10)
    _load(SALES, "run_3", [[_sale("1", 11, note="값")]], minute=20)
    assert DataStore().changes(SALES, "run_3").changed[0].columns == (
        ColumnChange("amount", "10", "11"),
    )


def test_only_the_first_rows_up_to_the_limit_are_shown() -> None:
    _load(SALES, "run_1", [[_sale(day, 10) for day in "123"]])
    _load(SALES, "run_2", [[_sale(day, 11) for day in "123"]], minute=10)
    found = DataStore().changes(SALES, "run_2", limit=2)
    assert [change.key["day"] for change in found.changed] == ["1", "2"]


def test_a_group_shows_disappeared_and_added_rows() -> None:
    _load(TRADES, "run_1", [[_trade(10), _trade(20)]])
    _load(TRADES, "run_2", [[_trade(10), _trade(30)]], minute=10)
    _load(TRADES, "run_3", [[_trade(10), _trade(40)]], minute=20)

    found = DataStore().changes(TRADES, "run_2")
    assert found.changed == []
    assert found.disappeared == [{"region": "서울", "price": "20"}]
    # 옛 수집에서 새로 생긴 행도 오늘 값이 아니라 그때 값으로 보인다.
    assert found.added == [{"region": "서울", "price": "30"}]


def test_a_group_row_removed_and_made_again_in_one_run_is_not_a_change() -> None:
    _load(TRADES, "run_1", [[_trade(10), _trade(10)]])
    _load(TRADES, "run_2", [[_trade(20)], [_trade(10)]], minute=10)
    found = DataStore().changes(TRADES, "run_2")
    assert found.added == []
    assert found.disappeared == [{"region": "서울", "price": "10"}]


def test_reading_changes_does_not_change_the_store() -> None:
    _load(SALES, "run_1", [[_sale("1", 10)]])
    _load(SALES, "run_2", [[_sale("1", 11)]], minute=10)
    path = DataStore().path
    # 열 이력이 없는 예전 저장소처럼 만들어도 읽을 수 있고, 읽기가 표를 만들지 않는다.
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE dataset_columns")
    before = path.read_bytes()
    assert DataStore().changes(SALES, "run_2").changed
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as db:
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'dataset_columns'"
        ).fetchall()
    assert tables == []


def test_an_unknown_run_is_an_error_without_repeating_it() -> None:
    _load(SALES, "run_1", [[_sale("1", 10)]])
    with pytest.raises(LoadError) as caught:
        DataStore().changes(SALES, "없는번호")
    assert "없는번호" not in str(caught.value)
    with pytest.raises(LoadError):
        DataStore().changes(TRADES)


def _worldbank(value: object) -> dict[str, Any]:
    return {
        "source_id": "2",
        "indicator_id": "지표",
        "country_id": "KOR",
        "date": "2024",
        "value": value,
    }


def test_data_changes_command_shows_text_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    dataset = CATALOG["worldbank_data"].dataset
    _load(dataset, "run_1", [[_worldbank(10)]])
    _load(dataset, "run_2", [[_worldbank(11)]], minute=10)

    assert main(["data", "changes", "worldbank_data"]) == 0
    shown = capsys.readouterr().out
    assert "바뀐 행:" in shown
    assert "country_id=KOR" in shown
    assert "  value: 10 → 11" in shown

    assert main(["data", "changes", "worldbank_data", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["changed"][0]["columns"] == [{"column": "value", "old": "10", "new": "11"}]

    assert main(["data", "changes", "worldbank_data", "--run", "run_1", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["run_id"] == "run_1"
    assert found["changed"] == found["added"] == found["disappeared"] == []


def test_collect_names_the_changes_command_only_when_rows_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded = Loaded(received=1, changed=1)
    monkeypatch.setattr(
        cli, "collect", lambda *args, **kwargs: SimpleNamespace(run_id="run_9", loaded=loaded)
    )
    args = ["collect", "worldbank_data", "--indicators", "ABC.DEF"]
    assert main(args) == 0
    assert "automaticrest data changes worldbank_data --run run_9" in capsys.readouterr().out

    loaded = Loaded(received=1, added=1)
    assert main(args) == 0
    assert "data changes" not in capsys.readouterr().out


def test_resume_names_the_changes_command_when_rows_disappeared(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = CATALOG["worldbank_data"].dataset
    store = DataStore()
    store.start_run(dataset, "run_1", {}, 2)
    store.load_piece(dataset, "run_1", 1, {}, [_worldbank(10)], collected_at=START)
    loaded = Loaded(received=1, removed=1)
    monkeypatch.setattr(cli, "resume", lambda *args, **kwargs: SimpleNamespace(loaded=loaded))

    assert main(["run", "resume", "run_1"]) == 0
    assert "automaticrest data changes worldbank_data --run run_1" in capsys.readouterr().out
