"""법령 용어 정의 찾기의 아홉 번째 수정 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

from automaticrest.law_definitions import find_definitions, meaning_at

_ORDER = 0


def _row(
    kind: str,
    text: str,
    article: str = "3",
    para: str = "",
    item: str = "",
    sub: str = "",
) -> dict[str, str]:
    """법령 행 하나를 만든다."""
    global _ORDER
    _ORDER += 1
    return {
        "순서": str(_ORDER),
        "구분": kind,
        "조문번호": article,
        "조문가지번호": "",
        "항번호": para,
        "항가지번호": "",
        "호번호": item,
        "호가지번호": "",
        "목번호": sub,
        "목가지번호": "",
        "조문제목": "",
        "내용": text,
    }


def test_repeated_chapter_name_under_parts_keeps_its_own_range() -> None:
    """편마다 되풀이되는 장 이름이 앞 장의 범위를 덮지 않는다."""
    rows = [
        _row("제목", "제1편 첫째", article=""),
        _row("제목", "제1장 총칙", article=""),
        _row("항", "① 돈(이하 이 장에서 “값”이라 한다)을 낸다.", para="①"),
        _row("조", "제4조(신청) 신청한다.", article="4"),
        _row("제목", "제2편 둘째", article=""),
        _row("제목", "제1장 총칙", article=""),
        _row("조", "제10조(신청) 신청한다.", article="10"),
        _row("조", "제11조(신청) 신청한다.", article="11"),
    ]
    found = find_definitions(rows)
    assert [(d.scope_place, d.scope_from, d.scope_to) for d in found] == [
        ("제1장", "제3조", "제4조")
    ]
    assert meaning_at(found, "값", "제4조제1항") is not None
    assert meaning_at(found, "값", "제10조제1항") is None


def test_item_scope_written_in_a_sub_item_covers_the_whole_item() -> None:
    """목에서 쓴 이 호에서의 뜻은 그 호 전체에 미친다."""
    rows = [_row("목", "가. 이 호에서 “값”이란 정한 수를 말한다.", para="①", item="2.", sub="가.")]
    found = find_definitions(rows)
    assert [(d.scope, d.scope_place) for d in found] == [("item", "제3조제1항제2호")]
    assert meaning_at(found, "값", "제3조제1항제2호") is not None
    assert meaning_at(found, "값", "제3조제1항제2호나목") is not None
    assert meaning_at(found, "값", "제3조제1항제3호") is None


def test_names_joined_with_hogeun_are_both_found() -> None:
    """혹은으로 이은 두 이름을 이란과 이하 모두에서 찾는다."""
    found = find_definitions(
        [_row("항", "이 법에서 “갑” 혹은 “을”이란 같은 사람을 말한다.", para="①")]
    )
    assert [(d.term, d.scope) for d in found] == [("갑", "law"), ("을", "law")]
    found = find_definitions([_row("항", "돈(이하 “갑” 혹은 “을”이라 한다)을 낸다.", para="①")])
    assert [d.term for d in found] == ["갑", "을"]
