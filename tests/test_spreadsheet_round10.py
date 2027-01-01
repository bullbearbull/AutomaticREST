"""표 칸 값의 수식 방지 규칙 10라운드 버그 테스트 — 지어낸 칸 값만 쓴다."""

from __future__ import annotations

import pytest

from automaticrest.collect.spreadsheet import spreadsheet_safe_cell


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\uff1d1+1", "'\uff1d1+1"),
        ("\uff0b1+1", "'\uff0b1+1"),
        ("\uff0d2+3", "'\uff0d2+3"),
        ("\uff20SUM(A1:A2)", "'\uff20SUM(A1:A2)"),
        (" \uff1d1+1", "' \uff1d1+1"),
    ],
)
def test_a_full_width_formula_start_is_guarded(value: str, expected: str) -> None:
    """전각 수식 시작 글자도 일부 환경에서는 수식으로 읽혀 막는다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\uff0d1,234", "\uff0d1,234"),
        ("\uff0b5\uff05", "\uff0b5\uff05"),
        ("\uff0d", "\uff0d"),
    ],
)
def test_a_full_width_plain_number_stays_a_number(value: str, expected: str) -> None:
    """전각으로 쓴 그냥 숫자와 빈칸 표시 대시는 그대로 둔다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("-1,234 ", "-1,234 "),
        ("+5%\t", "+5%\t"),
        (" -3.5 ", " -3.5 "),
        ("- ", "- "),
        (" - ", " - "),
    ],
)
def test_trailing_whitespace_leaves_numbers_and_a_dash_alone(value: str, expected: str) -> None:
    """뒤 공백이 붙어도 그냥 숫자와 빈칸 표시 대시는 그대로 둔다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\x00=1+1", "'\x00=1+1"),
        ("\x01=1+1", "'\x01=1+1"),
        ("\x1b@SUM(A1:A2)", "'\x1b@SUM(A1:A2)"),
        (" \x00-2+3", "' \x00-2+3"),
        ("\ufeff=1+1", "'\ufeff=1+1"),
        ("\u200b=1+1", "'\u200b=1+1"),
    ],
)
def test_a_formula_behind_a_control_or_invisible_character_is_guarded(
    value: str, expected: str
) -> None:
    """제어 문자나 보이지 않는 글자 뒤에 숨은 수식도 막는다."""
    assert spreadsheet_safe_cell(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\x01총무팀", "\x01총무팀"),
        ("\ufeff총무팀", "\ufeff총무팀"),
        ("-1,23 ", "'-1,23 "),
        ("- 항목 ", "'- 항목 "),
    ],
)
def test_plain_text_and_bad_numbers_keep_the_old_rule(value: str, expected: str) -> None:
    """수식이 아닌 글과 숫자 모양이 아닌 값은 예전 규칙대로 둔다."""
    assert spreadsheet_safe_cell(value) == expected
