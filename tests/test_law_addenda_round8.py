"""부칙 읽기 여덟 번째 라운드 버그 테스트 — 지어낸 법령 글만 쓴다."""

from __future__ import annotations

from datetime import date

from automaticrest.law_addenda import EXPIRES, START, read_addenda


def test_start_day_skips_earlier_date_not_followed_by_buteo() -> None:
    """앞쪽에 다른 날짜가 있어도 '부터'가 붙은 시행일을 찾는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법(2026년 1월 1일 공포)은 2026년 7월 1일부터 시행한다.",
    )
    assert len(rules) == 1
    assert rules[0].kind == START
    assert rules[0].starts_on == date(2026, 7, 1)
    assert rules[0].certain is True


def test_expires_until_skips_earlier_date_not_followed_by_kkaji() -> None:
    """앞쪽에 다른 날짜가 있어도 '까지'가 붙은 유효기간 끝 날을 찾는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(유효기간) 2026년 1월 1일 시행된 제5조의 개정규정은 "
        "2028년 12월 31일까지 효력을 가진다.",
    )
    assert len(rules) == 1
    assert rules[0].kind == EXPIRES
    assert rules[0].until == date(2028, 12, 31)
    assert rules[0].certain is True
    assert rules[0].targets == ("제5조",)


def test_dot_date_followed_by_space_does_not_split_sentence() -> None:
    """점 날짜 뒤의 빈칸에서 문장이 잘리지 않는다."""
    start = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 2026. 1. 1. 부터 시행한다.",
    )
    assert len(start) == 1
    assert start[0].kind == START
    assert start[0].starts_on == date(2026, 1, 1)
    assert start[0].certain is True

    expires = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(유효기간) 2026. 1. 1. 시행된 제5조의 개정규정은 2028. 12. 31.까지 효력을 가진다.",
    )
    assert len(expires) == 1
    assert expires[0].kind == EXPIRES
    assert expires[0].until == date(2028, 12, 31)
    assert expires[0].targets == ("제5조",)


def test_date_without_buteo_is_not_replaced_by_the_gap_phrase() -> None:
    """'부터'가 붙지 않은 날짜가 있으면 다른 문구로 시행일을 지어 내지 않는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 공포 후 6개월이 경과한 날과 2027년 1월 1일 중 빠른 날에 시행한다.",
    )
    assert [(rule.starts_on, rule.certain) for rule in rules] == [(None, False)]
