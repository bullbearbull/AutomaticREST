"""병합 전 살펴보기에서 나온 법령 읽기·조회의 경우."""

from __future__ import annotations

from automaticrest.collect.presets.law_committees import _value
from automaticrest.collect.presets.law_tree import _basic_info
from automaticrest.law_definitions import _Ctx, _scope_place


def test_item_scope_without_a_paragraph_covers_the_whole_item() -> None:
    assert _scope_place("item", _Ctx(), "제3조제2호가목") == "제3조제2호"


def test_partial_basic_info_keeps_the_fields_written_on_the_law_itself() -> None:
    law = {
        "법령일련번호": "10",
        "법령명": "가나다법",
        "기본정보": {"법종구분": "법률"},
    }

    basic = _basic_info(law)

    assert basic["법령일련번호"] == "10"
    assert basic["법령명"] == "가나다법"
    assert basic["법종구분"] == "법률"


def test_person_fields_with_padded_names_are_dropped() -> None:
    assert _value({" 신청인 ": "지어낸 이름", "메모": "남길 메모"}) == {"메모": "남길 메모"}
