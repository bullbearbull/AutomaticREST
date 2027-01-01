"""법령 인용 연결의 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

from automaticrest.law_citations import Citation, find_citations

_ORDER = 0


def _row(
    kind: str,
    text: str,
    article: str = "9",
    branch: str = "",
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
        "조문가지번호": branch,
        "항번호": para,
        "항가지번호": "",
        "호번호": item,
        "호가지번호": "",
        "목번호": sub,
        "목가지번호": "",
        "조문제목": "",
        "내용": text,
    }


def _base_rows() -> list[dict[str, str]]:
    """인용 대상이 되는 조·항·호·목 행을 만든다."""
    rows = []
    for article in ("3", "4", "5", "6", "7"):
        rows.append(_row("조", f"제{article}조(제목) 본문이다.", article=article))
    rows.append(_row("조", "제3조의2(제목) 본문이다.", article="3", branch="2"))
    rows.append(_row("항", "① 본문이다.", article="3", branch="2", para="①"))
    rows.append(
        _row(
            "호",
            "2. 본문이다.",
            article="3",
            branch="2",
            para="①",
            item="2.",
        )
    )
    rows.append(
        _row(
            "목",
            "가. 본문이다.",
            article="3",
            branch="2",
            para="①",
            item="2.",
            sub="가.",
        )
    )
    for para in ("①", "②", "③"):
        rows.append(_row("항", f"{para} 본문이다.", article="5", para=para))
    for item in ("1.", "2.", "3."):
        rows.append(_row("호", f"{item} 본문이다.", article="5", para="①", item=item))
    return rows


def _find(text: str, law_name: str = "가나다법", **kwargs: str) -> list[Citation]:
    """본문 행 하나를 붙여 인용을 찾는다."""
    rows = _base_rows()
    kwargs.setdefault("para", "①")
    rows.append(_row("항", text, **kwargs))
    return list(find_citations(rows, law_name))


def test_full_place_and_exists() -> None:
    """조·항·호·목이 모두 적힌 인용을 연결한다."""
    found = _find("① 제3조의2제1항제2호가목에 따른다.")
    assert len(found) == 1
    one = found[0]
    assert one.place == "제9조제1항"
    assert one.words == "제3조의2제1항제2호가목"
    assert one.law == ""
    assert one.target == "제3조의2제1항제2호가목"
    assert one.certain is True
    assert one.reason == ""
    assert one.exists is True


def test_missing_place_still_certain() -> None:
    """행에 없는 조를 가리켜도 확실함과 있음은 따로 적는다."""
    found = _find("① 제99조에 따른다.")
    assert found[0].certain is True
    assert found[0].exists is False


def test_article_list() -> None:
    """쉼표와 및으로 이은 조 목록을 각각 연결한다."""
    found = _find("① 제3조, 제4조 및 제5조에 따른다.")
    assert [one.article for one in found] == ["제3조", "제4조", "제5조"]
    assert all(one.law == "" and one.exists for one in found)


def test_paragraph_list_takes_article_before() -> None:
    """뒤 항은 앞 인용의 조를 물려받는다."""
    found = _find("① 제5조제2항 및 제3항에 따른다.")
    assert [one.target for one in found] == ["제5조제2항", "제5조제3항"]


def test_bare_paragraph_uses_written_article() -> None:
    """항만 적으면 적힌 조의 항으로 본다."""
    found = _find("① 제2항에 따른다.", article="5")
    assert found[0].target == "제5조제2항"
    assert found[0].exists is True


def test_ranges() -> None:
    """부터·까지와 · 범위의 처음과 끝을 적는다."""
    found = _find("① 제3조부터 제5조까지와 제6조·제7조에 따른다.")
    assert len(found) == 2
    assert (found[0].article, found[0].article_last) == ("제3조", "제5조")
    assert found[0].exists is True
    assert (found[1].article, found[1].article_last) == ("제6조", "제7조")


def test_paragraph_range_abbreviated_end() -> None:
    """범위 끝의 항만 적어도 조를 물려받는다."""
    found = _find("① 제5조제1항부터 제3항까지에 따른다.")
    assert found[0].target == "제5조제1항부터 제5조제3항까지"
    assert found[0].paragraph_last == "제3항"
    assert found[0].exists is True


def test_other_law_bracket() -> None:
    """「법령 이름」 뒤의 조는 그 법령을 가리킨다."""
    found = _find("① 「라마바법」 제6조제2항에 따른다.")
    assert found[0].law == "라마바법"
    assert found[0].target == "제6조제2항"
    assert found[0].exists is None


def test_same_law_after_bracket() -> None:
    """같은 법은 앞 인용의 법령으로 푼다."""
    found = _find("① 「라마바법」 제6조와 같은 법 제7조에 따른다.")
    assert [one.law for one in found] == ["라마바법", "라마바법"]


def test_same_law_decree_and_dongbeop() -> None:
    """같은 법 시행령과 동법을 앞 인용으로 푼다."""
    found = _find("① 「라마바법」 제6조와 같은 법 시행령 제3조에 따른다.")
    assert [one.law for one in found] == ["라마바법", "라마바법 시행령"]
    found = _find("① 「라마바법」 제6조와 동법 제7조에 따른다.")
    assert [one.law for one in found] == ["라마바법", "라마바법"]


def test_same_law_without_earlier_is_uncertain() -> None:
    """앞 인용이 없으면 같은 법을 짐작하지 않는다."""
    found = _find("① 같은 법 제5조에 따른다.")
    assert found[0].certain is False
    assert "앞" in found[0].reason
    assert found[0].exists is None


def test_same_law_with_two_earlier_is_uncertain() -> None:
    """앞 인용의 법령이 둘 이상이면 같은 법을 고르지 않는다."""
    found = _find("① 「라마바법」 제6조와 「사아자법」 제7조 및 같은 법 제3조에 따른다.")
    assert found[-1].certain is False
    assert "둘 이상" in found[-1].reason


def test_same_article_paragraph_item() -> None:
    """같은 조·같은 항·같은 호를 앞 인용으로 푼다."""
    found = _find("① 제5조제1항제2호와 같은 조 제2항, 같은 항 제3호에 따른다.")
    # 같은 항 앞에는 항이 둘이라 확실하지 않다.
    assert found[1].target == "제5조제2항"
    assert found[1].certain is True
    assert found[2].certain is False


def test_same_item() -> None:
    """같은 호 뒤의 목을 앞 인용의 호에 붙인다."""
    found = _find("① 제5조제1항제2호와 같은 호 가목에 따른다.")
    assert found[1].target == "제5조제1항제2호가목"
    assert found[1].certain is True


def test_previous_article_and_paragraph() -> None:
    """전조와 전항은 앞 인용보다 하나 앞을 가리킨다."""
    found = _find("① 제5조에 따른 전조와 제5조제3항에 따른 전항을 본다.")
    assert found[1].target == "제4조"
    assert found[1].certain is True
    assert found[3].target == "제5조제2항"
    assert found[3].certain is True


def test_previous_without_earlier_is_uncertain() -> None:
    """앞 인용이 없으면 전항을 적힌 자리로 짐작하지 않는다."""
    found = _find("① 전항에 따른다.", article="5", para="③")
    assert found[0].certain is False
    assert found[0].reason


def test_this_law() -> None:
    """이 법은 이 법령 자신을 가리킨다."""
    found = _find("① 이 법 제5조에 따른다.")
    assert found[0].law == ""
    assert found[0].exists is True


def test_parent_law_in_decree() -> None:
    """시행령에서 법은 모법을 가리킨다."""
    found = _find("① 법 제5조와 이 영 제3조에 따른다.", law_name="가나다법 시행령")
    assert found[0].law == "가나다법"
    assert found[0].exists is None
    assert found[1].law == ""
    assert found[1].exists is True


def test_parent_law_and_decree_in_rule() -> None:
    """시행규칙에서 법과 영은 모법과 그 시행령을 가리킨다."""
    found = _find("① 법 제5조와 영 제3조에 따른다.", law_name="가나다법 시행규칙")
    assert [one.law for one in found] == ["가나다법", "가나다법 시행령"]


def test_marks_headings_and_addenda_are_not_citations() -> None:
    """개정 표시, 제목 행, 부칙 행은 인용으로 보지 않는다."""
    rows = _base_rows()
    rows.append(_row("제목", "제2장 제5조에 관한 것", article=""))
    rows.append(_row("부칙", "제5조는 공포한 날부터 시행한다.", article=""))
    rows.append(_row("항", "① 본문이다. <개정 2026. 1. 1.> [전문개정 2026. 2. 2.]", para="①"))
    rows.append(_row("조", "제9조(제목) 본문이다."))
    found = find_citations(rows, "가나다법")
    assert found == ()


def test_list_in_other_law_keeps_law() -> None:
    """다른 법령의 조 목록은 뒤 조도 그 법령을 따른다."""
    found = _find("① 「라마바법」 제3조, 제4조 및 제5조에 따른다.")
    assert [one.law for one in found] == ["라마바법"] * 3


def test_separate_article_after_other_law_is_this_law() -> None:
    """목록이 아닌 뒤 조는 이 법령으로 본다."""
    found = _find("① 「라마바법」 제3조에 따라 제5조를 본다.")
    assert [one.law for one in found] == ["라마바법", ""]


def test_addendum_reference_is_uncertain() -> None:
    """부칙의 조는 이 법 조문으로 연결하지 않는다."""
    found = _find("① 부칙 제2조에 따른다.")
    assert found[0].certain is False
    assert "부칙" in found[0].reason


def test_each_item_words_are_not_citations() -> None:
    """다음 각 호·각 목은 특정 자리를 가리키지 않는다."""
    assert _find("① 다음 각 호와 각 목의 것을 본다.") == []
