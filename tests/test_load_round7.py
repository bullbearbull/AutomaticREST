"""저장소 열 이름 테스트 — 대소문자만 다른 칸 이름은 같은 칸이다."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest.datasets import Dataset
from automaticrest.load import DataStore, Loaded, LoadError

SALES = Dataset("sales", "worldbank", key=("shop", "day"))
START = datetime(2026, 12, 24, 9, 0, tzinfo=timezone(timedelta(hours=9)))


def _load(rows: list[dict[str, Any]], run_id: str) -> Loaded:
    store = DataStore()
    store.start_run(SALES, run_id, {}, 1)
    return store.load_piece(SALES, run_id, 1, {}, rows, collected_at=START)


def test_a_column_that_differs_only_in_case_is_the_same_column(tmp_path: Path) -> None:
    assert _load([{"shop": "1", "day": "1", "Note": "처음"}], "run_1") == Loaded(1, added=1)
    assert _load([{"shop": "1", "day": "2", "note": "나중"}], "run_2") == Loaded(1, added=1)
    assert DataStore().rows(SALES) == [
        {"shop": "1", "day": "1", "Note": "처음"},
        {"shop": "1", "day": "2", "Note": "나중"},
    ]
    path = DataStore().export_csv(SALES, tmp_path / "sales.csv")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["shop", "day", "Note"],
            ["1", "1", "처음"],
            ["1", "2", "나중"],
        ]


def test_columns_that_differ_only_in_case_in_one_piece_are_stored_once() -> None:
    rows = [
        {"shop": "1", "day": "1", "Note": "처음"},
        {"shop": "1", "day": "2", "note": "나중"},
    ]
    assert _load(rows, "run_1") == Loaded(received=2, added=2)
    assert DataStore().rows(SALES) == [
        {"shop": "1", "day": "1", "Note": "처음"},
        {"shop": "1", "day": "2", "Note": "나중"},
    ]


def test_equal_rows_that_differ_only_in_column_case_are_stored_once() -> None:
    rows = [
        {"shop": "1", "day": "1", "Note": "처음"},
        {"shop": "1", "day": "1", "note": "처음"},
    ]
    assert _load(rows, "run_1") == Loaded(received=2, added=1, unchanged=1)
    assert DataStore().rows(SALES) == [{"shop": "1", "day": "1", "Note": "처음"}]


def test_one_row_with_two_values_for_one_column_is_refused() -> None:
    with pytest.raises(LoadError):
        _load([{"shop": "1", "day": "1", "Note": "처음", "note": "나중"}], "run_1")
