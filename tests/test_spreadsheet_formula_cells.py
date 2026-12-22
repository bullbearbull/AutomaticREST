"""표 칸 값이 스프레드시트에서 수식으로 실행되지 않게 막는 규칙 테스트."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from automaticrest.collect.spreadsheet import spreadsheet_safe_cell

_FIXTURE = Path(__file__).parent / "fixtures" / "spreadsheet_formula_cells.json"
_CASES: list[tuple[str, str]] = [
    (case["input"], case["expected"])
    for case in json.loads(_FIXTURE.read_text(encoding="utf-8"))["cases"]
]


@pytest.mark.parametrize(("value", "expected"), _CASES)
def test_spreadsheet_safe_cell_follows_shared_cases(value: str, expected: str) -> None:
    assert spreadsheet_safe_cell(value) == expected
