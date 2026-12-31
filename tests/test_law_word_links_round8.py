"""용어 연계 프리셋의 공백 처리 경계 테스트."""

from __future__ import annotations

from automaticrest.collect.presets import law_word_links as wl


def test_relation_filters_trim_whitespace() -> None:
    """용어관계코드·용어관계 앞뒤 공백이 있어도 관계별 거르기가 동작한다."""
    rows = [
        {"용어관계코드": " 140301 ", "용어관계": "동의어"},
        {"용어관계코드": "", "용어관계": " 동의어 "},
        {"용어관계코드": "   ", "용어관계": "동의어"},
        {"용어관계코드": "140302", "용어관계": "반의어"},
    ]
    assert len(wl.synonyms(rows)) == 3
    assert len(wl.antonyms(rows)) == 1


def test_fill_relation_trims_whitespace_when_filling_missing_side() -> None:
    """관계 코드나 이름에 공백이 섞여 있어도 빈 쪽을 채운다."""
    from_code = wl._row(
        {"일상용어명": "집", "법령용어명": "주택", "용어관계코드": " 140301 "},
        wl._LINK_FIELDS,
        1,
    )
    assert from_code["용어관계"] == "동의어"

    from_word_blank_code = wl._row(
        {
            "일상용어명": "집",
            "법령용어명": "주택",
            "용어관계코드": "   ",
            "용어관계": " 반의어 ",
        },
        wl._LINK_FIELDS,
        1,
    )
    assert from_word_blank_code["용어관계코드"] == "140302"
