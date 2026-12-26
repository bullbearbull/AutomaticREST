"""법령 용어 정의 찾기의 첫 번째 수정 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

from automaticrest.law_definitions import Definition, find_definitions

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
