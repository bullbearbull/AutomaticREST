"""법령 용어 정의 찾기의 첫 번째 수정 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

import pytest

from automaticrest.law_definitions import Definition, find_definitions, meaning_at

_ORDER = 0


def _row(
    kind: str,
    text: str,
    article: str = "3",
    branch: str = "",
    para: str = "",
    item: str = "",
    sub: str = "",
    title: str = "",
) -> dict[str, str]:
    """법령 행 하나를 만든다."""
    global _ORDER
    _ORDER += 1
    return {
        "순서": str(_ORDER),
        "구분": kind,
        "조문번호": article,
        "조문가지번호": branch,
        "항번호": para,
        "항가지번호": "",
        "호번호": item,
        "호가지번호": "",
        "목번호": sub,
        "목가지번호": "",
        "조문제목": title,
        "내용": text,
    }


def _one(text: str, **kwargs: str) -> list[Definition]:
    """문장 하나로 행을 만들어 정의를 찾는다."""
    return list(find_definitions([_row("항", text, para="①", **kwargs)]))


def test_iran_scope_named_article_paragraph() -> None:
    """이란 정의의 제5조제2항 범위를 그대로 읽는다."""
    found = _one("이 법 제5조제2항에서 “값”이란 정한 수를 말한다.")
    assert [(d.term, d.scope, d.scope_place) for d in found] == [("값", "paragraph", "제5조제2항")]


def test_ira_scope_this_article_paragraph() -> None:
    """이하 정의의 이 조 제2항 범위를 항까지 읽는다."""
    found = _one("돈(이하 이 조 제2항에서 “값”이라 한다)을 낸다.")
    assert [(d.term, d.scope, d.scope_place) for d in found] == [("값", "paragraph", "제3조제2항")]


def test_ira_scope_paragraph_without_article() -> None:
    """이하 정의의 제2항 범위를 이 조의 항으로 읽는다."""
    found = _one("돈(이하 제2항에서 “값”이라 한다)을 낸다.")
    assert [(d.term, d.scope, d.scope_place) for d in found] == [("값", "paragraph", "제3조제2항")]


def test_ira_names_with_ina() -> None:
    """이나로 이은 두 이름을 모두 찾는다."""
    found = _one("돈(이하 “갑”이나 “을”이라 한다)을 낸다.")
    assert [d.term for d in found] == ["갑", "을"]


def test_phrase_keeps_commas_inside_brackets_and_quotes() -> None:
    """괄호와 따옴표 안 쉼표는 구절을 가르지 않는다."""
    found = _one("금전(현금, 어음)(이하 “금전등”이라 한다)을 지급한다.")
    assert found[0].phrase == "금전(현금, 어음)"
    found = _one("“가, 나”(이하 “다”라 한다)를 낸다.")
    assert found[0].phrase == "“가, 나”"


@pytest.mark.parametrize(
    "front",
    [
        "법 제5조제2항제3호에서",
        "제35조(요건) 영 제5조제2항에서",
        "② 「가나다법」 제5조에서",
        "법 제4조제1항 각 호 외의 부분 및 같은 조 제2항제1호에서",
        "③ 법 별표 3 제19호에서",
    ],
)
def test_a_place_of_another_law_is_not_a_place_here(front: str) -> None:
    """시행령이 가리킨 법의 자리를 이 영의 자리로 확실하다고 하지 않는다."""
    (found,) = _one(f"{front} “대통령령으로 정하는 값”이란 정한 수를 말한다.")
    assert (found.scope, found.scope_place, found.certain) == ("article", "제3조", False)


@pytest.mark.parametrize(
    ("front", "place"),
    [
        ("제5조제2항에서", "제5조제2항"),
        ("② 제2항에서", "제3조제2항"),
        ("제3조(값) ① 이 영 제5조제2항에서", "제5조제2항"),
        ("서류를 낸다. 제5조제1항 및 제2항에서", "제3조제2항"),
    ],
)
def test_a_place_of_this_law_is_still_read(front: str, place: str) -> None:
    """앞에 다른 법령이 없으면 적힌 자리를 그대로 읽는다."""
    (found,) = _one(f"{front} “값”이란 정한 수를 말한다.")
    assert (found.scope, found.scope_place, found.certain) == ("paragraph", place, True)


def test_a_scope_range_covers_this_article_and_the_ones_between() -> None:
    """이 조부터 제5조까지는 이 조와 사이의 가지 조까지 모두 담는다."""
    rows = [
        _row(
            "항", "① 회의(이하 이 조부터 제5조까지 및 제8조에서 “위원회”라 한다)를 둔다.", para="①"
        ),
        _row("조", "제4조(구성) 위원회는 다섯 명이다.", article="4"),
        _row("조", "제4조의2(임기) 임기는 2년이다.", article="4", branch="2"),
        _row("조", "제5조(회의) 회의는 달마다 연다.", article="5"),
        _row("조", "제6조(보고) 위원회는 보고한다.", article="6"),
        _row("조", "제8조(수당) 위원회에 수당을 준다.", article="8"),
    ]
    found = find_definitions(rows)
    places = [d.scope_place for d in found]
    assert places == ["제3조", "제4조", "제4조의2", "제5조", "제8조"]
    assert meaning_at(found, "위원회", "제4조의2") is not None
    assert meaning_at(found, "위원회", "제6조") is None


@pytest.mark.parametrize(
    ("scope", "places"),
    [
        ("이 조ㆍ제6조 및 제7조", ["제3조", "제6조", "제7조"]),
        ("이 항, 제12항제3호 및 제4호", ["제3조제1항", "제3조제12항제3호", "제3조제12항제4호"]),
        ("제10조제8항, 같은 조 제9항제4호", ["제10조제8항", "제10조제9항제4호"]),
        ("이 조 및 별표 제3호", ["제3조"]),
        ("이 호 및 제8호", ["제3조제1항제7호", "제3조제1항제8호"]),
    ],
)
def test_scopes_written_side_by_side(scope: str, places: list[str]) -> None:
    """나란히 적은 범위는 앞 자리를 이어받고, 이 조와 이 호도 빠뜨리지 않는다."""
    text = f"가. 돈(이하 {scope}에서 “값”이라 한다)을 낸다."
    found = find_definitions([_row("목", text, para="①", item="7.", sub="가.")])
    assert [d.scope_place for d in found] == places


def test_phrase_inside_an_open_bracket() -> None:
    """닫히지 않은 괄호 안에서 정한 말은 그 안의 구절만 가리킨다."""
    found = _one("사업자[국가, 「가나다법」에 따른 지방공사(이하 “공사”라 한다)를 말한다]가 낸다.")
    assert found[0].phrase == "「가나다법」에 따른 지방공사"
    found = _one("도지사, 구청장(자치구의 구청장을 말하며, 이하 “구청장”이라 한다)이 정한다.")
    assert found[0].phrase == "구청장(자치구의 구청장을 말하며,"
