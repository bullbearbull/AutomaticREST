"""병합 전 살펴보기에서 나온 조문 인용과 묶음 변경의 경우."""

from __future__ import annotations

import pytest

from automaticrest.collect.spreadsheet import spreadsheet_safe_cell
from automaticrest.law_citations import Citation, find_citations


def _row(kind: str, text: str, article: str, para: str = "", item: str = "") -> dict[str, str]:
    return {
        "구분": kind,
        "조문번호": article,
        "항번호": para,
        "호번호": item,
        "내용": text,
    }


def _find(text: str) -> list[Citation]:
    rows = [_row("조", f"제{n}조(가상) 본문이다.", str(n)) for n in range(3, 8)]
    rows.append(_row("항", text, "9", "②"))
    return list(find_citations(rows, "가나다법"))


@pytest.mark.parametrize(
    "text",
    [
        "라마바법 제6조에 따른다.",
        "라마바법 시행령 제6조에 따른다.",
        "부칙의 제3조에 따른다.",
        "부칙 제2조 및 제3조에 따른다.",
    ],
)
def test_other_law_and_annex_places_are_not_certain(text: str) -> None:
    found = _find(text)
    assert found
    assert not any(one.certain for one in found)


@pytest.mark.parametrize(
    "text",
    [
        "별지 제1호서식에 따른다.",
        "별표 1 제2호와 같다.",
        "법률 제1234호로 정한다.",
        "다목적 시설을 둔다.",
        "사전조사를 하고 차이 조정을 거친 이 조치에 따른다.",
    ],
)
def test_attachment_numbers_and_plain_words_are_not_citations(text: str) -> None:
    assert _find(text) == []


def test_relative_words_without_spaces_and_dong_forms() -> None:
    found = _find("「라마바법」 제6조와 같은법 제7조, 동조 제2항에 따른다.")
    # 같은법은 앞 법령으로 풀고, 조가 둘이라 동조는 고르지 않는다.
    assert [(one.law, one.certain) for one in found] == [
        ("라마바법", True),
        ("라마바법", True),
        ("", False),
    ]
    assert [one.target for one in found[:2]] == ["제6조", "제7조"]
    assert "둘 이상" in found[2].reason


def test_a_dotted_list_keeps_the_law_of_the_first_one() -> None:
    found = _find("「라마바법」 제3조·제4조·제5조에 따른다.")
    assert [(one.law, one.target) for one in found] == [
        ("라마바법", "제3조"),
        ("라마바법", "제4조"),
        ("라마바법", "제5조"),
    ]


def test_mok_letters_after_ha_and_their_branches() -> None:
    assert _find("제5조제1항제2호거목에 따른다.")[0].target == "제5조제1항제2호거목"
    assert _find("제5조제1항제2호가목의2에 따른다.")[0].target == "제5조제1항제2호가목의2"


def test_this_item_outside_an_item_is_not_certain() -> None:
    assert not _find("이 호에 따른다.")[0].certain


@pytest.mark.parametrize("start", ["\x7f", "\x80", "\x9f"])
def test_formula_after_a_control_character_is_guarded(start: str) -> None:
    assert spreadsheet_safe_cell(start + "=1+1").startswith("'")
