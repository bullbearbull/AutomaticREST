"""법령 용어 정의 찾기의 테스트 — 지어낸 문장만 쓴다."""

from __future__ import annotations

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
        "법령ID": "000001",
        "법령명": "가나다법",
        "공포일자": "20260101",
        "공포번호": "1",
        "시행일자": "20260101",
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
        "조문시행일자": "",
        "내용": text,
        "부칙공포일자": "",
        "부칙공포번호": "",
    }


def _one(text: str, **kwargs: str) -> list[Definition]:
    """문장 하나로 행을 만들어 정의를 찾는다."""
    return list(find_definitions([_row("항", text, para="①", **kwargs)]))


def test_law_scope_iran() -> None:
    """이 법에서로 시작하는 정의를 찾는다."""
    found = _one("이 법에서 “증권”이란 권리가 표시된 것을 말한다.")
    assert [(d.term, d.scope, d.scope_place, d.form) for d in found] == [
        ("증권", "law", "", "이란")
    ]


def test_definition_list_with_sub_items() -> None:
    """용어 목록의 호와 그 아래 목을 함께 담는다."""
    rows = [
        _row(
            "조",
            "제2조(정의) 이 법에서 사용하는 용어의 뜻은 다음과 같다.",
            article="2",
            title="정의",
        ),
        _row(
            "호",
            "1. “개인정보”란 살아 있는 사람에 관한 정보로서 다음 목의 것을 말한다.",
            article="2",
            item="1.",
        ),
        _row("목", "가. 이름", article="2", item="1.", sub="가."),
        _row("목", "나. 주소", article="2", item="1.", sub="나."),
        _row("호", "2. “처리”란 모으고 쓰는 일을 말한다.", article="2", item="2."),
    ]
    found = find_definitions(rows)
    assert [d.term for d in found] == ["개인정보", "처리"]
    assert "가. 이름" in found[0].text
    assert found[0].place == "제2조제1호"
    assert found[0].scope == "law"


def test_list_item_without_malhada() -> None:
    """목록 항목은 말한다는 말이 없어도 정의로 본다."""
    rows = [
        _row("항", "① 이 법에서 사용하는 용어의 뜻은 다음과 같다.", article="2", para="①"),
        _row("호", "1. “기록”이란 종이에 적은 것", article="2", para="①", item="1."),
    ]
    found = find_definitions(rows)
    assert [d.term for d in found] == ["기록"]


def test_bracket_after_law() -> None:
    """이하로 줄여 부르는 말을 찾고 앞 구절을 담는다."""
    found = _one("금전, 그 밖의 재산적 가치가 있는 것(이하 “금전등”이라 한다)을 지급한다.")
    assert len(found) == 1
    assert found[0].term == "금전등"
    assert found[0].after is True
    assert found[0].scope == "law"
    assert "것" in found[0].phrase


def test_bracket_article_scope() -> None:
    """이 조에서 줄여 부르는 말은 조 범위로 담는다."""
    found = _one("이 조에 따른 인가(이하 이 조에서 “본인가”라 한다)를 받아야 한다.")
    assert [(d.term, d.scope, d.scope_place) for d in found] == [("본인가", "article", "제3조")]


def test_bracket_paragraph_gata() -> None:
    """이하 이 항에서 같다는 앞 용어를 쓴다."""
    found = _one("“담당자”는 신청을 받는다. 담당자(이하 이 항에서 같다)는 기록한다.")
    assert [(d.term, d.scope, d.scope_place) for d in found] == [
        ("담당자", "paragraph", "제3조제1항")
    ]


def test_bracket_gata_only() -> None:
    """이하 같다도 앞 용어를 쓴다."""
    found = _one("“담당자”(이하 같다)는 신청을 받는다.")
    assert [d.term for d in found] == ["담당자"]
    assert found[0].after is True


def test_bracket_two_articles() -> None:
    """이 조 및 다른 조에서 줄여 부르면 두 범위로 담는다."""
    found = _one("허가(이하 이 조 및 제77조의3에서 “본허가”이라 한다)를 받아야 한다.")
    assert [(d.term, d.scope_place) for d in found] == [
        ("본허가", "제3조"),
        ("본허가", "제77조의3"),
    ]
    assert meaning_at(found, "본허가", "제77조의3제1항") is not None


def test_several_terms_one_sentence() -> None:
    """한 문장의 정의 둘을 모두 찾는다."""
    found = _one("“갑”이란 첫째를 말하고, “을”이란 둘째를 말한다.")
    assert [d.term for d in found] == ["갑", "을"]


def test_two_names_one_term() -> None:
    """또는으로 이은 두 이름을 각각 담는다."""
    found = _one("이 법에서 “甲” 또는 “乙”이란 같은 사람을 말한다.")
    assert [d.term for d in found] == ["甲", "乙"]


def test_straight_quotes() -> None:
    """곧은 따옴표도 용어로 읽는다."""
    found = _one('이 법에서 "증권"이란 권리를 말한다.')
    assert [d.term for d in found] == ["증권"]


def test_chapter_scope_and_meaning_at() -> None:
    """장 범위는 그 장의 조에서만 적용된다."""
    rows = [
        _row("제목", "제1장 총칙", article=""),
        _row("조", "제1조(목적) 목적을 정한다.", article="1"),
        _row("제목", "제2장 허가", article=""),
        _row("항", "① 이 장에서 “허가”란 미리 받는 승인을 말한다.", article="5", para="①"),
        _row("조", "제6조(신청) 신청한다.", article="6"),
        _row("제목", "제3장 감독", article=""),
        _row("조", "제9조(감독) 감독한다.", article="9"),
    ]
    found = find_definitions(rows)
    assert [(d.term, d.scope, d.scope_place) for d in found] == [("허가", "chapter", "제2장")]
    assert meaning_at(found, "허가", "제6조제1항") is not None
    assert meaning_at(found, "허가", "제9조제1항") is None
    assert meaning_at(found, "허가", "제1조") is None


def test_part_and_section_scope() -> None:
    """편과 절 범위를 읽는다."""
    rows = [
        _row("제목", "제2편 사업", article=""),
        _row("항", "① 이 편에서 “사업”이란 물건을 파는 일을 말한다.", article="10", para="①"),
        _row("제목", "제1절 신청", article=""),
        _row("항", "① 이 절에서 “신청”이란 서류를 내는 일을 말한다.", article="11", para="①"),
    ]
    found = find_definitions(rows)
    assert [(d.term, d.scope, d.scope_place) for d in found] == [
        ("사업", "part", "제2편"),
        ("신청", "section", "제1절"),
    ]


def test_article_and_paragraph_iran_scope() -> None:
    """이 조에서와 이 항에서의 범위를 읽는다."""
    found = _one("이 조에서 “기준”이란 정해진 값을 말한다.")
    assert (found[0].scope, found[0].scope_place) == ("article", "제3조")
    found = _one("이 항에서 “기준”이란 정해진 값을 말한다.")
    assert (found[0].scope, found[0].scope_place) == ("paragraph", "제3조제1항")


def test_borrowed_iran() -> None:
    """다른 법령에서 빌린 뜻은 그 자리를 담는다."""
    found = _one("이 법에서 “임원”이란 「라마법」 제4조의2에 따른 임원을 말한다.")
    assert found[0].borrowed == "「라마법」 제4조의2"


def test_borrowed_bracket() -> None:
    """괄호 정의에서도 빌린 뜻을 담는다."""
    found = _one("「라마법」 제7조에 따른 회사(이하 “대상회사”라 한다)는 신고한다.")
    assert found[0].borrowed == "「라마법」 제7조"


def test_same_term_two_scopes_narrowest() -> None:
    """같은 용어는 가장 좁은 범위가 이긴다."""
    rows = [
        _row("항", "① 이 법에서 “기준”이란 넓은 값을 말한다.", article="2", para="①"),
        _row("항", "① 이 조에서 “기준”이란 좁은 값을 말한다.", article="5", para="①"),
    ]
    found = find_definitions(rows)
    assert len(found) == 2
    picked = meaning_at(found, "기준", "제5조제2항")
    assert picked is not None and "좁은" in picked.text
    picked = meaning_at(found, "기준", "제6조")
    assert picked is not None and "넓은" in picked.text


def test_after_not_before() -> None:
    """이하로 정한 뜻은 그 자리보다 앞에서 적용되지 않는다."""
    rows = [
        _row("항", "① 위원회(이하 “심의회”라 한다)를 둔다.", article="10", para="①"),
    ]
    found = find_definitions(rows)
    assert meaning_at(found, "심의회", "제9조") is None
    assert meaning_at(found, "심의회", "제10조제1항") is not None
    assert meaning_at(found, "심의회", "제11조") is not None


def test_bracket_named_article_scope() -> None:
    """이하 제5조에서 줄여 부르는 범위를 읽는다."""
    found = _one("승인(이하 제5조에서 “본승인”이라 한다)을 받는다.")
    assert [(d.scope, d.scope_place) for d in found] == [("article", "제5조")]


def test_bracket_item_scope() -> None:
    """이하 이 호에서 줄여 부르는 범위를 읽는다."""
    rows = [_row("호", "1. 서류(이하 이 호에서 “자료”라 한다)를 낸다.", item="1.", para="①")]
    found = find_definitions(rows)
    assert [(d.scope, d.scope_place) for d in found] == [("item", "제3조제1항제1호")]


def test_long_phrase_uncertain() -> None:
    """괄호 앞 구절이 길면 확실하지 않다고 표시한다."""
    found = _one(
        "신청인이 제출한 서류와 관계 기관이 확인한 자료와 "
        "현장에서 직접 살펴본 내용을 모두 검토한 뒤에 "
        "정하는 금액(이하 “기준금액”이라 한다)을 고시한다."
    )
    assert len(found) == 1
    assert found[0].certain is False


def test_definition_article_title() -> None:
    """정의 조의 문장은 법 전체 범위로 본다."""
    rows = [
        _row("항", "① “용어”란 이 조에서 쓰는 말을 말한다.", article="2", para="①", title="정의")
    ]
    found = find_definitions(rows)
    assert [(d.term, d.scope) for d in found] == [("용어", "law")]


def test_branch_article_place() -> None:
    """가지번호가 있는 조의 자리를 만든다."""
    rows = [
        _row("항", "① 이 조에서 “값”이란 정한 수를 말한다.", article="77", branch="3", para="①")
    ]
    found = find_definitions(rows)
    assert found[0].place == "제77조의3제1항"
    assert found[0].scope_place == "제77조의3"


def test_item_number_branch() -> None:
    """호 가지번호를 자리로 만든다."""
    rows = [
        _row("항", "① 용어의 뜻은 다음과 같다.", article="2", para="①"),
        _row("호", "1의6. “값”이란 정한 수를 말한다.", article="2", para="①", item="1의6."),
    ]
    found = find_definitions(rows)
    assert found[0].place == "제2조제1항제1호의6"


def test_meaning_at_none() -> None:
    """없는 용어는 None을 돌려준다."""
    assert meaning_at([], "값", "제1조") is None


# --- 함정: 찾으면 안 되는 문장들 ---


def test_trap_rewrite_next_items() -> None:
    """다음 각 호를 바꿔 읽는 문장은 정의가 아니다."""
    assert _one("“다음 각 호”는 “다음 각 목”으로 본다.") == []


def test_trap_seen_as() -> None:
    """로 본다로 바꿔 읽는 문장은 정의가 아니다."""
    assert _one("이 경우 “신청인”은 “신고인”으로 본다.") == []


def test_trap_form_name() -> None:
    """서식 이름은 정의가 아니다."""
    assert _one("별지 제1호서식 “신청서”에 따라 제출한다.") == []


def test_trap_addendum_replacement() -> None:
    """부칙의 낱말 바꾸기는 정의가 아니다."""
    rows = [_row("부칙", "「라마법」 중 “갑”을 “을”로 한다. 이하 “병”이라 한다.", article="")]
    assert find_definitions(rows) == ()


def test_trap_question() -> None:
    """묻는 문장은 정의가 아니다."""
    assert _one("“정의”란 무엇인지 묻는다.") == []


def test_trap_title_of_work() -> None:
    """제목 뒤에 오는 이란은 정의가 아니다."""
    assert _one("“행복”이란 제목의 글을 읽는다.") == []


def test_trap_replacement_main_text() -> None:
    """낱말을 바꾸는 문장은 정의가 아니다."""
    assert _one("“위원회”를 “심의회”로 한다.") == []


def test_trap_law_name_brackets() -> None:
    """법령 이름 괄호는 용어가 아니다."""
    assert _one("「가나다법」이란 이름의 법을 따른다.") == []


def test_trap_quoted_word_use() -> None:
    """말을 인용한 문장은 정의가 아니다."""
    assert _one("그는 “빠른”이란 말을 자주 썼다.") == []


def test_trap_next_subitems() -> None:
    """다음 각 목은 용어가 아니다."""
    assert _one("“다음 각 목”이란 아래에 적은 것을 말한다.") == []


def test_trap_bare_ira_in_notice() -> None:
    """이하 없는 이라 한다는 정의로 보지 않는다."""
    assert _one("안내문은 이를 “접수”이라 한다.") == []


def test_trap_heading_row() -> None:
    """제목 행의 글은 정의가 아니다."""
    rows = [_row("제목", "제1장 “허가”란 무엇인가", article="")]
    assert find_definitions(rows) == ()


def test_trap_word_search() -> None:
    """단어를 찾는 문장은 정의가 아니다."""
    assert _one("“용어”란 단어를 사전에서 검색한다.") == []


def test_trap_gata_without_term() -> None:
    """앞 용어 없는 이하 같다는 찾지 않는다."""
    assert _one("신청을 받는다. 이하 같다.") == []


def test_trap_each_item() -> None:
    """각 호는 용어가 아니다."""
    assert _one("“각 호”란 아래 항목을 말한다.") == []


def test_trap_form_field() -> None:
    """서식 칸 이름은 정의가 아니다."""
    assert _one("신청서 “갑”란에 이름을 적는다.") == []


def test_trap_called_by_name() -> None:
    """이름으로 부르는 문장은 정의가 아니다."""
    assert _one("그를 “대장”이란 이름으로 부른다.") == []


def test_trap_book_title() -> None:
    """책 제목 뒤의 이란은 정의가 아니다."""
    assert _one("“바다”란 책을 빌렸다.") == []


def test_trap_phrase_mention() -> None:
    """문구를 언급하는 문장은 정의가 아니다."""
    assert _one("“즉시”란 문구를 지운다.") == []


def test_trap_addendum_iran() -> None:
    """부칙의 이란 문장은 찾지 않는다."""
    rows = [_row("부칙", "이 법에서 “값”이란 정한 수를 말한다.", article="")]
    assert find_definitions(rows) == ()


def test_two_names_in_bracket() -> None:
    """괄호에서 정한 두 이름을 각각 돌려준다."""
    found = _one("돈과 물건(이하 “갑자산” 또는 “을자산”이라 한다)을 맡긴다.")
    assert [(d.term, d.certain) for d in found] == [("갑자산", False), ("을자산", False)]


def test_each_names_in_bracket() -> None:
    """각각으로 정한 이름을 모두 찾는다."""
    found = _one("가입자와 수탁자(이하 각각 “가입자”, “수탁자”라 한다)는 계약한다.")
    assert [d.term for d in found] == ["가입자", "수탁자"]


def test_next_name_after_hago() -> None:
    """이라 하고 뒤에 이어 정한 이름도 찾는다."""
    found = _one("감독기관(이하 “기관”이라 하고, 그 장을 “기관장”이라 한다)에 낸다.")
    assert [d.term for d in found] == ["기관", "기관장"]


def test_trap_gata_after_other_word() -> None:
    """괄호 앞이 따옴표 용어가 아니면 앞의 용어를 끌어오지 않는다."""
    found = _one("“증권”이란 표를 말한다. 중개업자(겸영은 제외한다. 이하 같다)는 신고한다.")
    assert [(d.term, d.form) for d in found] == [("증권", "이란")]


def test_trap_form_column_with_saying() -> None:
    """`란은`은 서식의 칸이라 정의가 아니다."""
    assert _one("서식의 “비고”란은 비워 두는 것을 말한다.") == []


def test_paragraph_scope_skips_branch_paragraph() -> None:
    """이 항의 뜻은 가지 번호가 붙은 다른 항에 미치지 않는다."""
    rows = [_row("항", "① 돈(이하 이 항에서 “본금”이라 한다)을 낸다.", para="①")]
    found = find_definitions(rows)
    assert meaning_at(found, "본금", "제3조제1항제2호") is not None
    assert meaning_at(found, "본금", "제3조제1항의2") is None


def test_item_scope_holds_sub_items() -> None:
    """이 호의 뜻은 아래 목에도 미친다."""
    rows = [_row("호", "1. 서류(이하 이 호에서 “자료”라 한다)를 낸다.", item="1.", para="①")]
    found = find_definitions(rows)
    assert meaning_at(found, "자료", "제3조제1항제1호가목") is not None


def test_phrase_without_article_heading() -> None:
    """구절에 조 번호와 제목이 섞이지 않는다."""
    found = _one("제3조(적용) 금전 그 밖의 재산(이하 “금전등”이라 한다)을 맡긴다.")
    assert found[0].phrase == "금전 그 밖의 재산"


def test_trap_amending_text_rows() -> None:
    """개정문의 글은 정의로 읽지 않는다."""
    rows = [_row("개정문", "이 법에서 “값”이란 정한 수를 말한다.", article="")]
    assert find_definitions(rows) == ()
