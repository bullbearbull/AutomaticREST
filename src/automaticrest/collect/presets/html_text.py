"""법제처 응답에 섞여 오는 HTML 표기를 글로 다듬는다."""

from __future__ import annotations

import html
import re
from typing import Any

_BLOCK = r"br|p|div|li|tr|table|tbody|thead|tfoot|ul|ol|h[1-6]|hr|blockquote"
_INLINE = r"img|span|a|b|i|u|em|strong|font|sup|sub|td|th|pre|code|small|center"
_BLOCK_TAG = re.compile(rf"</?(?:{_BLOCK})\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(rf"</?(?:{_BLOCK}|{_INLINE})\b[^>]*>", re.IGNORECASE)
_CELL_END = re.compile(r"</\s*t[dh]\s*>", re.IGNORECASE)
_ENTITY = re.compile(r"&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")


def clean_text(value: str) -> str:
    """알려진 HTML 태그와 줄바꿈 표기만 다듬는다. 표기가 없으면 그대로 돌려준다."""
    if not (_TAG.search(value) or _ENTITY.search(value)):
        return value
    text = _BLOCK_TAG.sub("\n", value)
    text = _TAG.sub("", _CELL_END.sub(" ", text))
    text = html.unescape(text)
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clean_value(value: Any) -> Any:
    """글자, 목록, 객체 안의 글자를 모두 `clean_text`로 다듬는다."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return [clean_value(item) for item in value]
    if isinstance(value, dict):
        return {name: clean_value(item) for name, item in value.items()}
    return value
