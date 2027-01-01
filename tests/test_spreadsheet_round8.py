"""표 칸 값의 수식 방지 규칙 8라운드 버그 테스트 — 지어낸 칸 값만 쓴다."""

from __future__ import annotations

import pytest

from automaticrest.collect.spreadsheet import spreadsheet_safe_cell


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\n=1+1", "'\n=1+1"),
        ("\n@SUM(A1:A2)", "'\n@SUM(A1:A2)"),
        ("\n- 항목", "'\n- 항목"),
    ],
)
def test_a_formula_after_a_line_feed_is_guarded(value: str, expected: str) -> None:
    """줄바꿈(LF) 다음에 이어지는 수식도 앞에 '를 붙여 막는다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" =1+1", "' =1+1"),
        ("  @SUM(A1:A2)", "'  @SUM(A1:A2)"),
        (" -2+3", "' -2+3"),
        ("\v=1+1", "'\v=1+1"),
        ("\f=1+1", "'\f=1+1"),
        ("\u3000=1+1", "'\u3000=1+1"),
    ],
)
def test_a_formula_behind_leading_whitespace_is_guarded(value: str, expected: str) -> None:
    """앞 공백이 가려도 그 뒤에 오는 수식은 막는다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" -1,234", " -1,234"),
        ("  -", "  -"),
        (" 총무팀", " 총무팀"),
        (" -1,23", "' -1,23"),
    ],
)
def test_leading_whitespace_leaves_numbers_and_plain_text_alone(value: str, expected: str) -> None:
    """앞 공백 뒤라도 그냥 숫자와 수식이 아닌 글은 그대로 둔다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ""),
        (" ", " "),
        ("\t", "'\t"),
        ("\r", "'\r"),
        ("\t ", "'\t "),
    ],
)
def test_whitespace_only_values_keep_the_old_rule(value: str, expected: str) -> None:
    """공백만 있는 값은 예전처럼 탭·CR로 시작할 때만 '를 붙인다."""
    assert spreadsheet_safe_cell(value) == expected
