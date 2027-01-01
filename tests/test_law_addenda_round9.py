"""부칙 읽기 아홉 번째 라운드 버그 테스트 — 지어낸 법령 글만 쓴다."""

from __future__ import annotations

from datetime import date

from automaticrest.law_addenda import EXPIRES, GRACE, START, read_addenda


def test_compound_duration_counts_every_part() -> None:
    """'1년 6개월'처럼 이어 적은 기간은 두 부분을 모두 센다."""
    start = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 공포 후 1년 6개월이 경과한 날부터 시행한다.",
    )
    assert [(rule.kind, rule.starts_on, rule.certain) for rule in start] == [
        (START, date(2027, 7, 2), True)
    ]
    grace = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 2026년 1월 1일부터 시행한다.\n"
        "제2조(경과조치) 이 법 시행일부터 1년 6개월 이내에 시설을 갖추어"
        " 적합하도록 하여야 한다.",
    )
    assert (grace[1].kind, grace[1].until) == (GRACE, date(2027, 6, 30))
    expires = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 2026년 1월 1일부터 시행한다.\n"
        "제2조(유효기간) 이 법은 시행일부터 2년 6개월간 효력을 가진다.",
    )
    assert (expires[1].kind, expires[1].until) == (EXPIRES, date(2028, 6, 30))


def test_duration_after_promulgation_is_not_promulgation_day() -> None:
    """'공포한 날부터 6개월 후'는 공포일이 아니라 여섯 달 뒤이다."""
    for sentence, expected in (
        ("이 법은 공포한 날부터 6개월 후부터 시행한다.", date(2026, 7, 1)),
        ("이 법은 공포일부터 30일 후부터 시행한다.", date(2026, 1, 31)),
        ("이 법은 공포 후 6개월부터 시행한다.", date(2026, 7, 1)),
    ):
        rules = read_addenda("20001", date(2026, 1, 1), f"제1조(시행일) {sentence}")
        assert [(rule.kind, rule.starts_on, rule.certain) for rule in rules] == [
            (START, expected, True)
        ]


def test_wave_dash_range_expands_every_article() -> None:
    """물결표(\u223c)로 이은 범위도 사이의 조를 모두 대상으로 넣는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조\u223c제7조 및 제9조의 개정규정은 이 법 시행 이후"
        " 체결하는 계약부터 적용한다.",
    )
    assert rules[0].targets == ("제5조", "제6조", "제7조", "제9조")
    assert rules[0].certain is True
    paragraphs = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조제1항\u223c제3항의 개정규정은 이 법 시행 이후"
        " 체결하는 계약부터 적용한다.",
    )
    assert paragraphs[0].targets == ("제5조제1항", "제5조제2항", "제5조제3항")
