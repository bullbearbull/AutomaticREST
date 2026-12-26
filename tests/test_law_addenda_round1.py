"""부칙 읽기 첫 라운드 버그 테스트 — 지어낸 법령 글만 쓴다."""

from __future__ import annotations

from datetime import date

from automaticrest.law_addenda import read_addenda


def test_naeji_range_expands_articles_and_paragraphs() -> None:
    """내지로 이은 범위도 사이의 조·항을 모두 대상으로 넣는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조 내지 제7조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다.",
    )
    assert rules[0].targets == ("제5조", "제6조", "제7조")
    paragraphs = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조제2항 내지 제4항의 개정규정은 이 법 시행 이후"
        " 체결하는 계약부터 적용한다.",
    )
    assert paragraphs[0].targets == ("제5조제2항", "제5조제3항", "제5조제4항")
    assert paragraphs[0].whole_act is False


def test_branch_range_expands_middle_branches() -> None:
    """가지조·가지호 범위도 사이의 가지번호를 모두 대상으로 넣는다."""
    rules = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조의2부터 제5조의4까지의 개정규정은 이 법 시행 이후"
        " 체결하는 계약부터 적용한다.",
    )
    assert rules[0].targets == ("제5조의2", "제5조의3", "제5조의4")
    ho = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조제1항제2호의2부터 제5조제1항제2호의4까지의 개정규정은"
        " 이 법 시행 이후 체결하는 계약부터 적용한다.",
    )
    assert ho[0].targets == (
        "제5조제1항제2호의2",
        "제5조제1항제2호의3",
        "제5조제1항제2호의4",
    )
    to_branch = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제2조(적용례) 제5조부터 제7조의2까지의 개정규정은 이 법 시행 이후"
        " 체결하는 계약부터 적용한다.",
    )
    assert to_branch[0].targets == ("제5조", "제6조", "제7조", "제7조의2")


def test_grace_and_expires_end_on_month_end_when_day_is_missing() -> None:
    """해당일이 없는 달에서는 유예·효력이 그 달 마지막 날까지 이어진다."""
    grace = read_addenda(
        "20001",
        date(2026, 1, 1),
        "제1조(시행일) 이 법은 2026년 8월 31일부터 시행한다.\n"
        "제2조(경과조치) 이 법 시행일부터 6개월 이내에 시설을 갖추어"
        " 적합하도록 하여야 한다.",
    )
    assert grace[1].until == date(2027, 2, 28)
    expires = read_addenda(
        "20001",
        date(2024, 1, 1),
        "제1조(시행일) 이 법은 2024년 2월 29일부터 시행한다.\n"
        "제2조(유효기간) 이 법은 시행일부터 5년간 효력을 가진다.",
    )
    assert expires[1].until == date(2029, 2, 28)
