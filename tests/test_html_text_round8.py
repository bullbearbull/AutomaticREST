"""HTML 글 다듬기의 CRLF 줄바꿈과 닫는 태그 공백 처리를 검증한다."""

from __future__ import annotations

from automaticrest.collect.presets import html_text


def test_crlf_between_block_tags_is_collapsed_without_cr() -> None:
    """CRLF 줄바꿈이 섞인 블록 태그 사이에서도 \\r 없이 빈 줄 하나만 남아야 한다."""
    assert html_text.clean_text("<p>가</p>\r\n<p>나</p>") == "가\n\n나"


def test_closing_tags_with_space_after_slash_are_removed() -> None:
    """닫는 태그의 `/` 뒤 공백도 `_CELL_END`와 마찬가지로 지워야 한다."""
    assert html_text.clean_text("<p>가</ p>") == "가"
    assert html_text.clean_text("<span>가</ span>") == "가"
