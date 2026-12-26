"""부칙 적용 규칙 읽기 테스트 — 지어낸 법령 글만 쓴다."""

from __future__ import annotations

import random
import re
from datetime import date

import pytest

from automaticrest.law_addenda import AddendumRule, read_addenda

PROMULGATED = date(2024, 10, 22)
NUMBER = "20001"

SAMPLE_TEXTS = (
    "부칙 <제20001호>\n제1조(시행일) 이 법은 공포한 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다."
    " 다만, 제12조 및 제15조제2항의 개정규정은 공포 후 1년이 경과한 날부터 시행한다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제2조(적용례) ① 제249조의4제2항부터 제7항까지의 개정규정은 이 법 시행 이후"
    " 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다. ② 같은 조 제1항의 개정규정은"
    " 이 법 시행 이후 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다.",
    "제2조(적용례) 제165조의4의 개정규정은 이 법 시행 이후 제165조의4제1항에 따른"
    " 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다.",
    "제3조(경과조치) 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따른다.",
    "제4조(경과조치) 이 법 시행 당시 종전의 규정에 따라 등록한 자는"
    " 제12조의 개정규정에 따라 등록한 것으로 본다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제2조(경과조치) 이 법 시행일부터 2년 이내에 제8조에 따른 시설을 갖추어"
    " 적합하도록 하여야 한다.",
    "제5조(경과조치) 제9조의 개정규정은 이 법 시행 당시 수사 중인 사건에도 적용한다.",
    "제7조(유효기간) 제2조부터 제4조까지의 규정은 2028년 12월 31일까지 효력을 가진다.",
    '제8조(다른 법률의 개정) ① 가나다법 제3조 중 "제1항"을 "제2항"으로 한다.'
    " ② 라마바법 제5조를 삭제한다.",
    "제9조(다른 법령과의 관계) 이 법 시행 당시 다른 법령에서 종전의 규정을 인용한"
    " 경우에는 이 법의 해당 규정을 인용한 것으로 본다.",
    "제4조(경과조치) 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따라"
    " 처벌할 수 있으며, 이 법 시행 당시 수사 중인 사건에도 적용한다.",
    "제5조(적용례) 이 법 시행 이후 체결하는 계약부터 적용한다."
    " 다만, 국가와 지방자치단체가 체결하는 계약에 대하여는 그러하지 아니하다.",
    "제10조(부칙의 적용) 이 법의 시행에 필요한 사항은 따로 정한다.",
    "부칙 <제20001호>\n이 법은 공포한 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포 후 3개월이 경과한 날부터 시행한다.",
    "제1조(시행일) 이 법은 2027년 1월 1일부터 시행한다.",
    "제1조(시행일) 이 법은 2027. 1. 1.부터 시행한다.",
    "제1조(시행일) 이 법은 공포 후 30일이 경과한 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포 후 2주가 지난 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포한 날부터 6개월이 경과한 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포일부터 30일이 지난 날부터 시행한다.",
    "제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 제3조의 개정규정은"
    " 이 법 시행 이후 체결하는 계약부터 적용한다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제2조(경과조치) 제4조의 개정규정은 이 법 시행일부터 1년까지는 적합한 것으로 본다.",
    "제2조(경과조치) 제2조의 개정규정은 이 법 시행 전에 체결한 계약에 대하여는"
    " 종전의 규정에 따른다.",
    "제2조(적용례) 제3조의 개정규정은 이 법 시행 후 최초로 지정받는 경우부터 적용한다.",
    "제2조(적용례) 이 법은 이 법 시행 이후 개설되는 계좌부터 적용한다.",
    "제4조(경과조치) 이 법 시행 당시 종전의 규정에 따라 허가를 받은 자는 이 법에 따라"
    " 허가를 받은 것으로 보며, 허가를 신청한 자는 허가를 신청한 것으로 본다.",
    "제3조(적용례) ① 제10조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다."
    " ② 같은 개정규정은 이 법 시행 당시 수사 중인 사건에도 적용한다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제7조(유효기간) 이 법은 시행일부터 5년간 효력을 가진다.",
    "제2조(유효기간) 이 법은 공포 후 3개월이 경과한 날까지 효력을 가진다.",
    "제3조(유효기간) 제5조는 2028년 2월 30일까지 효력을 가진다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제2조(경과조치) ① 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따른다."
    " ② 이 법 시행 당시 수사 중인 사건에도 적용한다.",
    "제11조(특례) 이 법의 시행에 필요한 사항은 따로 정한다.",
    "제11조(특례) 제12조에 따른 경우에는 이 법을 적용하지 아니한다.",
    "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
    "제2조(경과조치) ① 이 법 시행일부터 2년 이내에 제8조에 따른 시설을 갖추어"
    " 적합하도록 하여야 한다.",
)


def _read(text: str, promulgated: date = PROMULGATED) -> tuple[AddendumRule, ...]:
    """지어낸 부칙 글을 읽는다."""
    return read_addenda(NUMBER, promulgated, text)


def _all_samples() -> tuple[AddendumRule, ...]:
    """여러 테스트에 쓰는 표본 글 전체의 규칙을 모은다."""
    rules: list[AddendumRule] = []
    for text in SAMPLE_TEXTS:
        rules.extend(_read(text))
    return tuple(rules)


def test_start_on_promulgation_day() -> None:
    rules = _read("부칙 <제20001호>\n제1조(시행일) 이 법은 공포한 날부터 시행한다.")
    assert len(rules) == 1
    rule = rules[0]
    assert (rule.number, rule.place, rule.title) == (NUMBER, "부칙 제1조", "시행일")
    assert rule.kind == "start"
    assert rule.starts_on == PROMULGATED
    assert rule.targets == ()
    assert rule.whole_act is True
    assert rule.mentions == ()
    assert (rule.event, rule.exception, rule.until) == ("", "", None)
    assert rule.certain is True
    assert rule.text == "이 법은 공포한 날부터 시행한다."


@pytest.mark.parametrize(
    ("promulgated", "span", "expected"),
    [
        (date(2024, 10, 22), "6개월", date(2025, 4, 23)),
        (date(2026, 9, 8), "3개월", date(2026, 12, 9)),
    ],
)
def test_start_after_months_matches_given_examples(
    promulgated: date, span: str, expected: date
) -> None:
    rules = _read(f"제1조(시행일) 이 법은 공포 후 {span}이 경과한 날부터 시행한다.", promulgated)
    assert [rule.starts_on for rule in rules] == [expected]


@pytest.mark.parametrize(
    ("promulgated", "span", "expected"),
    [
        (date(2024, 8, 31), "6개월", date(2025, 3, 1)),
        (date(2023, 8, 31), "6개월", date(2024, 3, 1)),
        (date(2024, 2, 29), "1년", date(2025, 3, 1)),
        (date(2026, 1, 31), "1개월", date(2026, 3, 1)),
        (date(2026, 12, 31), "3개월", date(2027, 4, 1)),
    ],
)
def test_start_month_ends_and_leap_years(promulgated: date, span: str, expected: date) -> None:
    rules = _read(f"제1조(시행일) 이 법은 공포 후 {span}이 경과한 날부터 시행한다.", promulgated)
    assert [rule.starts_on for rule in rules] == [expected]


def test_start_on_fixed_date() -> None:
    for sentence in ("이 법은 2027년 1월 1일부터 시행한다.", "이 법은 2027. 1. 1.부터 시행한다."):
        rules = _read(f"제1조(시행일) {sentence}")
        assert [(rule.kind, rule.starts_on) for rule in rules] == [("start", date(2027, 1, 1))]


@pytest.mark.parametrize(
    ("sentence", "promulgated", "expected"),
    [
        ("이 법은 공포 후 30일이 경과한 날부터 시행한다.", date(2026, 1, 1), date(2026, 2, 1)),
        ("이 법은 공포 후 2주가 지난 날부터 시행한다.", date(2026, 1, 1), date(2026, 1, 16)),
        (
            "이 법은 공포한 날부터 6개월이 경과한 날부터 시행한다.",
            date(2024, 10, 22),
            date(2025, 4, 23),
        ),
        ("이 법은 공포일부터 30일이 지난 날부터 시행한다.", date(2026, 1, 1), date(2026, 2, 1)),
        ("이 법은 공포일부터 시행한다.", date(2024, 10, 22), date(2024, 10, 22)),
    ],
)
def test_start_after_days_weeks_and_other_phrasings(
    sentence: str, promulgated: date, expected: date
) -> None:
    rules = _read(f"제1조(시행일) {sentence}", promulgated)
    assert [(rule.kind, rule.starts_on) for rule in rules] == [("start", expected)]


def test_proviso_start_gives_main_and_exception_rules() -> None:
    proviso = "다만, 제12조 및 제15조제2항의 개정규정은 공포 후 1년이 경과한 날부터 시행한다."
    rules = _read(f"제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. {proviso}")
    assert len(rules) == 2
    main, special = rules
    assert main.kind == special.kind == "start"
    assert main.whole_act is True
    assert main.targets == ()
    assert main.starts_on == date(2025, 4, 23)
    assert special.whole_act is False
    assert special.targets == ("제12조", "제15조제2항")
    assert special.starts_on == date(2025, 10, 23)
    assert main.exception == special.exception == proviso
    assert main.place == special.place == "부칙 제1조"


def test_haedoe_proviso_splits_into_two_rules() -> None:
    rules = _read(
        "제1조(시행일) 이 법은 공포한 날부터 시행하되, 제5조의 개정규정은"
        " 공포 후 6개월이 경과한 날부터 시행한다."
    )
    assert [(rule.kind, rule.targets, rule.starts_on) for rule in rules] == [
        ("start", (), PROMULGATED),
        ("start", ("제5조",), date(2025, 4, 23)),
    ]


def test_proviso_sentence_decides_its_own_kind() -> None:
    rules = _read(
        "제1조(시행일) 이 법은 공포한 날부터 시행한다."
        " 다만, 제3조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다."
    )
    assert [rule.kind for rule in rules] == ["start", "new_from"]
    exception_rule = rules[1]
    assert exception_rule.targets == ("제3조",)
    assert exception_rule.event == "체결하는 계약"
    assert exception_rule.starts_on is None
    assert exception_rule.exception.startswith("다만,")


def test_new_from_range_expands_every_place_in_full() -> None:
    rules = _read(
        "제2조(적용례) 제249조의4제2항부터 제7항까지의 개정규정은 이 법 시행 이후"
        " 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다."
    )
    assert len(rules) == 1
    rule = rules[0]
    assert rule.kind == "new_from"
    assert rule.targets == (
        "제249조의4제2항",
        "제249조의4제3항",
        "제249조의4제4항",
        "제249조의4제5항",
        "제249조의4제6항",
        "제249조의4제7항",
    )
    assert rule.event == "합병 등에 관한 이사회 결의를 하는 경우"
    assert rule.event in rule.text
    assert rule.whole_act is False
    assert rule.mentions == ()


def test_new_from_mention_goes_to_mentions_not_targets() -> None:
    rules = _read(
        "제2조(적용례) 제165조의4의 개정규정은 이 법 시행 이후 제165조의4제1항에 따른"
        " 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다."
    )
    assert len(rules) == 1
    rule = rules[0]
    assert rule.kind == "new_from"
    assert rule.targets == ("제165조의4",)
    assert rule.mentions == ("제165조의4제1항",)
    assert rule.event == "합병 등에 관한 이사회 결의를 하는 경우"
    assert "합병 등에 관한 이사회 결의를 하는 경우" in rule.text


def test_new_from_and_other_cues() -> None:
    rules = _read(
        "제3조(적용례) 제5조의 개정규정은 이 법 시행 후 최초로 지정받는 경우부터 적용한다."
    )
    assert [(rule.kind, rule.targets, rule.event) for rule in rules] == [
        ("new_from", ("제5조",), "지정받는 경우")
    ]
    whole = _read("제4조(적용례) 이 법은 이 법 시행 이후 개설되는 계좌부터 적용한다.")
    assert [(rule.kind, rule.whole_act, rule.event) for rule in whole] == [
        ("new_from", True, "개설되는 계좌")
    ]
    casual = _read(
        "제5조(적용례) 이 법 시행 이후 다른 법률에 따라 설립된 법인과 체결하는 계약부터 적용한다."
    )
    assert [rule.kind for rule in casual] == ["new_from"]


def test_old_before_whole_act_and_with_target() -> None:
    whole = _read("제3조(경과조치) 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따른다.")
    assert len(whole) == 1
    assert whole[0].kind == "old_before"
    assert whole[0].whole_act is True and whole[0].targets == ()
    assert whole[0].event == "이 법 시행 전의 위반행위"
    assert whole[0].event in whole[0].text
    targeted = _read(
        "제3조(경과조치) 제7조의 개정규정은 이 법 시행 전에 체결한 계약에 대하여는"
        " 종전의 규정에 따른다."
    )
    assert [(rule.kind, rule.targets, rule.event) for rule in targeted] == [
        ("old_before", ("제7조",), "이 법 시행 전에 체결한 계약")
    ]


def test_treated_as_event_targets_and_mentions() -> None:
    rules = _read(
        "제4조(경과조치) 이 법 시행 당시 종전의 규정에 따라 등록한 자는"
        " 제12조의 개정규정에 따라 등록한 것으로 본다."
    )
    assert len(rules) == 1
    rule = rules[0]
    assert rule.kind == "treated_as"
    assert rule.targets == ("제12조",)
    assert rule.event == "종전의 규정에 따라 등록한 자"
    assert rule.event in rule.text
    with_mention = _read(
        "제5조(경과조치) 이 법 시행 당시 제12조에 따른 허가를 받은 자는"
        " 제7조의 개정규정에 따라 허가를 받은 것으로 본다."
    )
    assert with_mention[0].targets == ("제7조",)
    assert with_mention[0].mentions == ("제12조",)


def test_grace_until_day_from_effective_date() -> None:
    rules = _read(
        "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
        "제2조(경과조치) 이 법 시행일부터 2년 이내에 제8조에 따른 시설을 갖추어"
        " 적합하도록 하여야 한다."
    )
    assert [rule.kind for rule in rules] == ["start", "grace"]
    grace = rules[1]
    assert grace.until == date(2026, 12, 31)
    assert grace.whole_act is True
    assert grace.mentions == ("제8조",)
    assert grace.certain is True


def test_grace_until_phrase_is_not_treated_as() -> None:
    rules = _read(
        "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
        "제2조(경과조치) 제4조의 개정규정은 이 법 시행일부터 1년까지는"
        " 적합한 것으로 본다."
    )
    assert [rule.kind for rule in rules] == ["start", "grace"]
    grace = rules[1]
    assert grace.targets == ("제4조",)
    assert grace.until == date(2025, 12, 31)
    assert grace.certain is True


def test_grace_without_start_date_is_uncertain() -> None:
    rules = _read("제2조(경과조치) 이 법 시행일부터 2년 이내에 시설을 갖추어야 한다.")
    assert [rule.kind for rule in rules] == ["grace"]
    assert rules[0].until is None
    assert rules[0].certain is False
    assert rules[0].reason.endswith("다.")


def test_also_before() -> None:
    rules = _read("제5조(경과조치) 제9조의 개정규정은 이 법 시행 당시 수사 중인 사건에도 적용한다.")
    assert len(rules) == 1
    assert (rules[0].kind, rules[0].targets, rules[0].event) == (
        "also_before",
        ("제9조",),
        "수사 중인 사건",
    )
    assert rules[0].event in rules[0].text


def test_expires_on_date_expands_targets() -> None:
    rules = _read(
        "제7조(유효기간) 제2조부터 제4조까지의 규정은 2028년 12월 31일까지 효력을 가진다."
    )
    assert len(rules) == 1
    rule = rules[0]
    assert rule.kind == "expires"
    assert rule.targets == ("제2조", "제3조", "제4조")
    assert rule.until == date(2028, 12, 31)
    assert rule.whole_act is False


def test_expires_from_effective_date_and_elapsed_day() -> None:
    rules = _read(
        "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
        "제7조(유효기간) 이 법은 시행일부터 5년간 효력을 가진다."
    )
    assert (rules[1].kind, rules[1].until, rules[1].whole_act) == (
        "expires",
        date(2029, 12, 31),
        True,
    )
    elapsed = _read(
        "제2조(유효기간) 이 법은 공포 후 3개월이 경과한 날까지 효력을 가진다.", date(2026, 1, 1)
    )
    assert (elapsed[0].kind, elapsed[0].until) == ("expires", date(2026, 4, 2))
    broken = _read("제3조(유효기간) 제5조는 2028년 2월 30일까지 효력을 가진다.")
    assert broken[0].kind == "expires"
    assert broken[0].until is None and broken[0].certain is False


def test_other_law_is_not_looked_inside() -> None:
    rules = _read(
        '제8조(다른 법률의 개정) ① 가나다법 제3조 중 "제1항"을 "제2항"으로 한다.'
        " ② 라마바법 제5조를 삭제한다."
    )
    assert [(rule.place, rule.kind, rule.certain) for rule in rules] == [
        ("부칙 제8조제1항", "other_law", True),
        ("부칙 제8조제2항", "other_law", True),
    ]
    assert all(rule.targets == () and rule.whole_act for rule in rules)
    assert rules[0].text.startswith("① 가나다법 제3조")
    assert rules[1].text.startswith("② 라마바법 제5조")


def test_other_law_relationship_is_not_treated_as() -> None:
    rules = _read(
        "제9조(다른 법령과의 관계) 이 법 시행 당시 다른 법령에서 종전의 규정을 인용한"
        " 경우에는 이 법의 해당 규정을 인용한 것으로 본다."
    )
    assert [(rule.kind, rule.certain) for rule in rules] == [("other_law", True)]


def test_sentence_decides_not_the_title() -> None:
    titled_start = _read(
        "제1조(시행일) 제5조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다."
    )
    assert titled_start[0].kind == "new_from"
    titled_apply = _read("제2조(적용례) 이 법은 공포한 날부터 시행한다.")
    assert (titled_apply[0].kind, titled_apply[0].starts_on) == ("start", PROMULGATED)
    fake_title = _read("제3조(시행일) 이 법 시행에 필요한 사항은 대통령령으로 정한다.")
    assert fake_title[0].kind == "other" and fake_title[0].certain is False


def test_two_rules_in_one_sentence() -> None:
    rules = _read(
        "제4조(경과조치) 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따라"
        " 처벌할 수 있으며, 이 법 시행 당시 수사 중인 사건에도 적용한다."
    )
    assert [rule.kind for rule in rules] == ["old_before", "also_before"]
    assert rules[0].event == "이 법 시행 전의 위반행위"
    assert rules[1].event == "수사 중인 사건"
    assert rules[0].place == rules[1].place == "부칙 제4조"


def test_compound_treated_as_sentence_gives_two_rules() -> None:
    rules = _read(
        "제4조(경과조치) 이 법 시행 당시 종전의 규정에 따라 허가를 받은 자는 이 법에 따라"
        " 허가를 받은 것으로 보며, 허가를 신청한 자는 허가를 신청한 것으로 본다."
    )
    assert [rule.kind for rule in rules] == ["treated_as", "treated_as"]
    assert rules[0].event == "종전의 규정에 따라 허가를 받은 자"
    assert rules[1].event == "허가를 신청한 자"


def test_same_jo_points_back_inside_the_same_addendum_article() -> None:
    rules = _read(
        "제2조(적용례) ① 제249조의4제2항부터 제7항까지의 개정규정은 이 법 시행 이후"
        " 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다. ② 같은 조 제1항의 개정규정은"
        " 이 법 시행 이후 합병 등에 관한 이사회 결의를 하는 경우부터 적용한다."
    )
    assert [rule.targets for rule in rules] == [
        (
            "제249조의4제2항",
            "제249조의4제3항",
            "제249조의4제4항",
            "제249조의4제5항",
            "제249조의4제6항",
            "제249조의4제7항",
        ),
        ("제249조의4제1항",),
    ]
    assert [rule.place for rule in rules] == ["부칙 제2조제1항", "부칙 제2조제2항"]


def test_same_amended_rule_points_back_to_earlier_paragraph() -> None:
    rules = _read(
        "제3조(적용례) ① 제10조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다."
        " ② 같은 개정규정은 이 법 시행 당시 수사 중인 사건에도 적용한다."
    )
    assert [(rule.kind, rule.targets) for rule in rules] == [
        ("new_from", ("제10조",)),
        ("also_before", ("제10조",)),
    ]


def test_same_jo_without_earlier_place_is_not_certain() -> None:
    rules = _read(
        "제2조(경과조치) 같은 조 제1항의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다."
    )
    assert rules[0].kind == "new_from"
    assert rules[0].targets == ()
    assert rules[0].certain is False


def test_generic_proviso_is_only_attached_as_exception() -> None:
    rules = _read(
        "제5조(적용례) 이 법 시행 이후 체결하는 계약부터 적용한다."
        " 다만, 국가와 지방자치단체가 체결하는 계약에 대하여는 그러하지 아니하다."
    )
    assert len(rules) == 1
    assert rules[0].kind == "new_from"
    assert rules[0].exception == (
        "다만, 국가와 지방자치단체가 체결하는 계약에 대하여는 그러하지 아니하다."
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "이 법의 시행에 필요한 사항은 따로 정한다.",
        "관계 기관의 장과 협의하여 정할 수 있다.",
        "제12조에 따른 경우에는 이 법을 적용하지 아니한다.",
        "이 법은 종전의 규정에 따라 이미 처리한 사항에 영향을 미치지 아니한다.",
        "이 법은 2027년 2월 30일부터 시행한다.",
    ],
)
def test_unrecognized_forms_end_as_other_with_certain_false(sentence: str) -> None:
    rules = _read(f"제11조(특례) {sentence}")
    assert len(rules) == 1
    assert rules[0].kind == "other"
    assert rules[0].certain is False
    assert rules[0].starts_on is None and rules[0].until is None


def test_plain_place_without_articles_and_paragraph_places() -> None:
    plain = _read("부칙 <제20002호>\n이 법은 공포한 날부터 시행한다.")
    assert [(rule.place, rule.title, rule.kind) for rule in plain] == [("부칙", "", "start")]
    paragraphed = _read(
        "제1조(시행일) 이 법은 2025년 1월 1일부터 시행한다.\n"
        "제2조(경과조치) ① 이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따른다."
        " ② 이 법 시행 당시 수사 중인 사건에도 적용한다."
    )
    assert [rule.place for rule in paragraphed] == [
        "부칙 제1조",
        "부칙 제2조제1항",
        "부칙 제2조제2항",
    ]


def test_whole_act_flag_matches_empty_targets_on_samples() -> None:
    for rule in _all_samples():
        assert rule.whole_act is (not rule.targets)
        assert set(rule.targets).isdisjoint(rule.mentions)
        assert all(spot.startswith("제") for spot in (*rule.targets, *rule.mentions))


def test_event_and_exception_are_taken_verbatim_from_text() -> None:
    for rule in _all_samples():
        if rule.event:
            assert rule.event in rule.text
        if rule.exception:
            assert rule.exception in rule.text
        assert rule.text in "".join(SAMPLE_TEXTS)


def test_reasons_are_short_korean_sentences_without_values() -> None:
    for rule in _all_samples():
        assert re.fullmatch(r"[가-힣 ]+다\.", rule.reason) is not None
        assert re.search(r"\d", rule.reason) is None
        assert not any(spot in rule.reason for spot in rule.targets)


def test_crlf_and_heading_on_same_line() -> None:
    rules = _read("부칙 <제20001호> 제1조(시행일) 이 법은 공포한 날부터 시행한다.\r\n")
    assert [(rule.place, rule.kind, rule.starts_on) for rule in rules] == [
        ("부칙 제1조", "start", PROMULGATED)
    ]


def test_input_checks_and_string_date() -> None:
    assert read_addenda(NUMBER, "2024-10-22", "") == ()
    assert read_addenda(NUMBER, "20241022", "   ") == ()
    rules = read_addenda(NUMBER, "2024-10-22", "제1조(시행일) 이 법은 공포한 날부터 시행한다.")
    assert rules[0].starts_on == PROMULGATED
    numbered = read_addenda(
        20001,  # type: ignore[arg-type]
        PROMULGATED,
        "제1조(시행일) 이 법은 공포한 날부터 시행한다.",
    )
    assert numbered[0].number == "20001"
    with pytest.raises(ValueError):
        read_addenda("", PROMULGATED, "제1조(시행일) 이 법은 공포한 날부터 시행한다.")
    with pytest.raises(ValueError):
        read_addenda(NUMBER, "2024-13-40", "")
    with pytest.raises(ValueError):
        read_addenda(NUMBER, date(2024, 10, 22), None)  # type: ignore[arg-type]


def test_at_least_forty_made_up_rules_with_all_kinds() -> None:
    rules = _all_samples()
    assert len(rules) >= 40
    kinds = {rule.kind for rule in rules}
    assert kinds == {
        "start",
        "new_from",
        "old_before",
        "treated_as",
        "grace",
        "also_before",
        "expires",
        "other_law",
        "other",
    }
    others = [rule for rule in rules if rule.kind == "other"]
    assert others and all(rule.certain is False for rule in others)
    for rule in rules:
        if rule.certain:
            continue
        assert (
            rule.kind == "other"
            or (rule.kind in {"grace", "expires"} and rule.until is None)
            # 대상을 앞에서 물려받았거나 찾지 못한 적용·경과 규칙
            or "대상 조문" in rule.reason
        )


_PLACES = ("가나다법", "라마바법", "사아자법", "차카타법")
_DATES = (date(2027, 1, 1), date(2028, 6, 30), date(2029, 12, 31))


def _random_text(rng: random.Random) -> tuple[str, list[str], list[str]]:
    """지어낸 문장으로 부칙 글 하나를 만든다. (글, 조 표시, 문단 글)"""
    lines: list[str] = []
    places: list[str] = []
    paragraphs: list[str] = []
    months = rng.randint(1, 12)

    def add(number: int, title: str, bodies: list[str]) -> None:
        places.append(f"부칙 제{number}조")
        if len(bodies) == 1:
            body = bodies[0]
        else:
            marks = "①②③④⑤⑥⑦⑧⑨⑩"
            body = " ".join(f"{marks[i]} {text}" for i, text in enumerate(bodies))
        paragraphs.extend(
            (f"{'①②③④⑤⑥⑦⑧⑨⑩'[i]} {text}" if len(bodies) > 1 else text)
            for i, text in enumerate(bodies)
        )
        lines.append(f"제{number}조({title}) {body}")

    add(
        1,
        "시행일",
        [
            rng.choice(
                [
                    "이 법은 공포한 날부터 시행한다.",
                    f"이 법은 공포 후 {months}개월이 경과한 날부터 시행한다.",
                    "이 법은 2025년 3월 1일부터 시행한다.",
                ]
            )
        ],
    )
    for number in range(2, rng.randint(3, 5) + 1):
        a = rng.randint(1, 40)
        b = a + rng.randint(0, 2)
        pick = rng.choice(
            [
                "new_from",
                "old_before",
                "treated_as",
                "grace",
                "also_before",
                "expires",
                "other_law",
                "other",
            ]
        )
        if pick == "new_from":
            add(
                number,
                "적용례",
                [
                    f"제{a}조의 개정규정은 이 법 시행 이후 체결하는 계약부터 적용한다.",
                    "같은 조 제1항의 개정규정은 이 법 시행 후 최초로"
                    " 영업소를 설치하는 경우부터 적용한다.",
                ],
            )
        elif pick == "old_before":
            add(
                number,
                "경과조치",
                ["이 법 시행 전의 위반행위에 대하여는 종전의 규정에 따른다."],
            )
        elif pick == "treated_as":
            add(
                number,
                "경과조치",
                [
                    f"이 법 시행 당시 종전의 규정에 따라 등록한 자는 제{a}조의 개정규정에 따라"
                    " 등록한 것으로 본다."
                ],
            )
        elif pick == "grace":
            add(
                number,
                "경과조치",
                [
                    f"이 법 시행일부터 {rng.randint(1, 3)}년 이내에"
                    f" 제{b}조에 따른 시설을 갖추어야 한다."
                ],
            )
        elif pick == "also_before":
            add(
                number,
                "경과조치",
                [f"제{a}조의 개정규정은 이 법 시행 당시 수사 중인 사건에도 적용한다."],
            )
        elif pick == "expires":
            until = rng.choice(_DATES)
            add(
                number,
                "유효기간",
                [
                    f"제{a}조부터 제{b}조까지의 규정은 {until.year}년 {until.month}월"
                    f" {until.day}일까지 효력을 가진다."
                ],
            )
        elif pick == "other_law":
            place = rng.choice(_PLACES)
            add(
                number,
                "다른 법률의 개정",
                [
                    f'{place} 제{a}조 중 "제1항"을 "제2항"으로 한다.',
                    f"{place} 제{b}조를 삭제한다.",
                ],
            )
        else:
            add(
                number,
                "특례",
                ["이 법의 시행에 필요한 사항은 따로 정한다."],
            )
    text = "부칙 <제20001호>\n" + "\n".join(lines)
    return text, places, paragraphs


def test_nothing_is_lost_on_random_texts() -> None:
    rng = random.Random(20261226)
    for _ in range(80):
        text, places, paragraphs = _random_text(rng)
        rules = read_addenda(NUMBER, PROMULGATED, text)
        assert rules, text
        covered = "".join(rule.text for rule in rules)
        for paragraph in paragraphs:
            assert any(paragraph in rule.text for rule in rules), (paragraph, text)
        for place in places:
            assert any(rule.place.startswith(place) for rule in rules), (place, text)
        assert covered
        for rule in rules:
            assert rule.place.startswith("부칙")
            assert rule.kind in {
                "start",
                "new_from",
                "old_before",
                "treated_as",
                "grace",
                "also_before",
                "expires",
                "other_law",
                "other",
            }
            assert rule.whole_act is (not rule.targets)
            if rule.event:
                assert rule.event in rule.text


@pytest.mark.parametrize(
    ("sentence", "kind", "targets"),
    [
        (
            "제3조(적용례) 제11조제9항제1호의2의 개정규정은 "
            "이 법 시행 이후 신청하는 경우부터 적용한다.",
            "new_from",
            ("제11조제9항제1호의2",),
        ),
        (
            "제3조(적용례) 제16조의2 개정규정은 이 법 시행 후 설립된 회사부터 적용한다.",
            "new_from",
            ("제16조의2",),
        ),
        (
            "제3조(적용례) 제16조 후단의 개정규정은 이 법 시행 이후 제출하는 경우부터 적용한다.",
            "new_from",
            ("제16조",),
        ),
        (
            "제3조(적용례) 제44조의 개정규정은 이 법 시행 당시 수사 중인 사건에 대해서도 적용한다.",
            "also_before",
            ("제44조",),
        ),
        (
            "제3조(경과조치) 이 법 시행 전에 맺은 계약에 "
            "대해서는 제18조의5의 개정규정에도 불구하고 "
            "종전의 규정에 따른다.",
            "old_before",
            ("제18조의5",),
        ),
        (
            "제3조(경과조치) 이 법 시행 전에 사유가 생긴 경우에는 제24조 단서의 개정규정을 "
            "적용하지 아니한다.",
            "old_before",
            (),
        ),
    ],
)
def test_wordings_seen_in_published_addenda(
    sentence: str, kind: str, targets: tuple[str, ...]
) -> None:
    (rule,) = read_addenda("1", "2026-01-01", sentence)
    assert rule.kind == kind
    if targets:
        assert rule.targets == targets


@pytest.mark.parametrize(
    ("places", "targets"),
    [
        (
            "제34조, 제42조제1항 및 제2항",
            ("제34조", "제42조제1항", "제42조제2항"),
        ),
        ("제44조제6호 및 제7호", ("제44조제6호", "제44조제7호")),
        ("제12조의3제2항(제5조에서 준용하는 경우를 포함한다)", ("제12조의3제2항",)),
        ("제7조(제3조를 포함한다) 및 제8조", ("제7조", "제8조")),
    ],
)
def test_places_joined_without_the_article_number(places: str, targets: tuple[str, ...]) -> None:
    sentence = f"제3조(적용례) {places}의 개정규정은 이 법 시행 이후 신청하는 경우부터 적용한다."
    (rule,) = read_addenda("1", "2026-01-01", sentence)

    assert rule.targets == targets
    assert rule.certain


def test_a_rule_whose_places_are_missed_is_not_certain() -> None:
    sentence = "제3조(적용례) 별표의 개정규정은 이 법 시행 이후 신청하는 경우부터 적용한다."
    (rule,) = read_addenda("1", "2026-01-01", sentence)

    assert not rule.targets
    assert not rule.certain
