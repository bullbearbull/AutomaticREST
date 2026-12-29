"""법령 용어 정의 찾기의 여덟 번째 수정 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

from automaticrest.law_definitions import find_definitions, meaning_at


def _row(
    kind: str,
    text: str,
    article: str = "3",
    para: str = "",
    item: str = "",
    title: str = "",
    order: str = "1",
) -> dict[str, str]:
    """법령 행 하나를 만든다."""
    return {
        "순서": order,
        "구분": kind,
        "조문번호": article,
        "조문가지번호": "",
        "항번호": para,
        "항가지번호": "",
        "호번호": item,
        "호가지번호": "",
        "목번호": "",
        "목가지번호": "",
        "조문제목": title,
        "내용": text,
    }


def test_ira_names_joined_with_middle_dot() -> None:
    """가운뎃점으로 이은 이하 용어 이름을 모두 찾는다."""
    for dot in ("·", "ㆍ"):
        found = find_definitions([_row("항", f"돈(이하 “갑”{dot}“을”이라 한다)을 낸다.", para="①")])
        assert [d.term for d in found] == ["갑", "을"]


def test_iran_names_joined_with_middle_dot_keep_scope() -> None:
    """가운뎃점으로 이은 이란 용어 이름과 앞의 범위를 함께 유지한다."""
    for dot in ("·", "ㆍ"):
        found = find_definitions(
            [_row("항", f"이 법 제5조제2항에서 “갑”{dot}“을”이란 정한 수를 말한다.", para="①")]
        )
        assert [(d.term, d.scope, d.scope_place, d.certain) for d in found] == [
            ("갑", "paragraph", "제5조제2항", True),
            ("을", "paragraph", "제5조제2항", True),
        ]


def test_heading_range_includes_article_with_only_paragraphs() -> None:
    """조 행 없이 항 행만 있는 조문도 장의 범위에 포함한다."""
    rows = [
        _row("제목", "제2장 총칙", order="1"),
        _row("조", "제3조(정의) 내용.", article="3", order="2"),
        _row("항", "① 돈(이하 이 장에서 “값”이라 한다)을 낸다.", article="4", para="①", order="3"),
        _row("제목", "제3장 벌칙", order="4"),
        _row("조", "제5조(벌칙) 내용.", article="5", order="5"),
    ]
    found = find_definitions(rows)
    assert (found[0].scope_from, found[0].scope_to) == ("제3조", "제4조")
    assert meaning_at(found, "값", "제4조제1항") is not None
    assert meaning_at(found, "값", "제5조제1항") is None
