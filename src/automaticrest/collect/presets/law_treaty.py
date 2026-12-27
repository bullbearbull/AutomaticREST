"""국가법령정보 프리셋 — 조약 전문 수집."""

from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from automaticrest.collect import client as collect
from automaticrest.collect.presets import law_go_kr as law

SOURCE = "법제처 국가법령정보센터"
LANGUAGE_CODES = {"ko": "010202", "en": "010203"}
TREATY_KINDS = {"440101": "양자조약", "440102": "다자조약"}
_FIELD_NAMES_TEXT = (
    "조약일련번호 조약명_한글 조약명_영문 조약구분코드 대통령재가일자 발효일자 조약번호 "
    "관보게재일자 국무회의심의일자 국무회의심의회차 국회비준동의여부 국회비준동의일자 "
    "서명일자 서명장소 비고 체결대상국가 체결대상국가한글 우리측국내절차완료통보 "
    "상대국측국내절차완료통보 양자조약분야코드 양자조약분야명 제2외국어종류 국가코드 "
    "조약내용 체결일자 체결장소 기탁처 다자조약분야코드 다자조약분야명 수락서기탁일자 국내발효일자"
)
FIELD_NAMES = _FIELD_NAMES_TEXT.split()
_HTML_BLOCK = [
    "br",
    "p",
    "div",
    "li",
    "tr",
    "table",
    "tbody",
    "thead",
    "tfoot",
    "ul",
    "ol",
    "hr",
    "blockquote",
]
_HTML_INLINE = [
    "img",
    "span",
    "a",
    "b",
    "i",
    "u",
    "em",
    "strong",
    "font",
    "sup",
    "sub",
    "td",
    "th",
    "pre",
    "code",
    "small",
    "center",
]
_HTML_CELL_END = re.compile(r"</\s*t[dh]\s*>", re.IGNORECASE)
_HTML_BLOCK_TAG = re.compile(r"</?(?:" + "|".join(_HTML_BLOCK) + r")\b[^>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(
    r"</?(?:" + "|".join(_HTML_BLOCK + _HTML_INLINE) + r")\b[^>]*>", re.IGNORECASE
)
_HTML_ENTITY = re.compile(r"&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")


class TreatyClient:
    """국가법령정보 조약 전문 API를 표준 라이브러리만으로 호출한다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: collect.Transport | None = None,
        limiter: collect.RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC와 전송·간격 제한 도구를 준비한다."""
        self._api_key = collect.resolve_api_key(oc, law.KEY_ENV_VAR)
        self._transport: collect.Transport = (
            collect.urllib_transport if transport is None else transport
        )
        self._limiter = collect.RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def text(self, treaty_id: int, language: str = "ko") -> dict[str, Any]:
        """조약 번호와 언어로 전문 하나를 받아 한 행으로 돌려준다."""
        number = _positive(treaty_id)
        lang = _language(language)
        with collect.masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(self._url(number, lang), self._timeout)
            row = _row_from_body(body, status)
        row["조약구분"] = TREATY_KINDS.get(str(row["조약구분코드"]), "")
        row["언어"] = lang
        row["본문상태"] = "있음" if _has_text(row["조약내용"]) else "없음"
        row["출처"] = SOURCE
        return collect.mask_secret_in_rows([row], self._api_key.secret)[0]

    def _url(self, treaty_id: int, language: str) -> str:
        """OC를 붙인 조약 전문 요청 주소를 만든다."""
        query = {
            law.KEY_PARAM: self._api_key.secret,
            law.TARGET_PARAM: "trty",
            "ID": str(treaty_id),
            "chrClsCd": LANGUAGE_CODES[language],
            law.TYPE_PARAM: law.OUTPUT_TYPE,
        }
        return f"{law.BASE_URL}/lawService.do?{urllib.parse.urlencode(query)}"


def collect_treaties(
    out_dir: Path,
    ids: Iterable[int],
    languages: Iterable[str] = ("ko",),
    *,
    oc: str | None = None,
    transport: collect.Transport | None = None,
    limiter: collect.RateLimiter | None = None,
) -> Path:
    """조약 번호와 언어별 전문을 `treaties.csv`로 저장한다."""
    numbers, langs = _ids(ids), _languages(languages)
    client = TreatyClient(oc, transport=transport, limiter=limiter)
    rows = [client.text(number, lang) for number in numbers for lang in langs]
    return collect.write_rows_csv(rows, Path(out_dir) / "treaties.csv")


def _positive(value: int) -> int:
    """1 이상의 정수인지 확인한다(참·거짓과 다른 형은 거부)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("조약 번호는 1 이상의 정수여야 합니다.")
    return value


def _language(value: str) -> str:
    """지원 언어가 ko 또는 en인지 확인한다."""
    if not isinstance(value, str) or value not in LANGUAGE_CODES:
        raise ValueError("language는 ko 또는 en이어야 합니다.")
    return value


def _ids(values: Iterable[int]) -> list[int]:
    """번호 목록을 검증하고 순서를 유지하며 중복을 뺀다."""
    items = _items(values, "ids는 비어 있지 않은 번호 목록이어야 합니다.")
    return list(dict.fromkeys(_positive(item) for item in items))


def _languages(values: Iterable[str]) -> list[str]:
    """언어 목록을 검증하고 순서를 유지하며 중복을 뺀다."""
    items = _items(values, "languages는 비어 있지 않은 언어 목록이어야 합니다.")
    return list(dict.fromkeys(_language(item) for item in items))


def _items(values: Iterable[Any], message: str) -> list[Any]:
    """반복 가능한 목록으로 바꾸고 빈 목록과 잘못된 형을 거부한다."""
    if isinstance(values, (str, bytes)):
        raise ValueError(message)
    try:
        items = list(values)
    except TypeError:
        raise ValueError(message) from None
    if not items:
        raise ValueError(message)
    return items


def _error(code: str, message: str, status: int) -> collect.ApiError:
    """국가법령정보 서비스 이름을 붙인 API 오류를 만든다."""
    return collect.ApiError(law.SERVICE, code, message, status=status)


def _row_from_body(body: bytes, status: int) -> dict[str, Any]:
    """응답 객체를 모아 전문 행 하나를 만든다."""
    payload = collect.decode_json_object(body)
    if payload is not None and law._envelope_text(payload) is not None:
        raise _error(law.ACCESS_DENIED, "인증에 실패했습니다.", status)
    if status != law.HTTP_OK:
        raise _error(str(status), "조약 응답을 받지 못했습니다.", status)
    if payload is None:
        if law._xml_envelope_text(body) is not None:
            raise _error(law.ACCESS_DENIED, "인증에 실패했습니다.", status)
        raise _error(law.INVALID_RESPONSE, "응답이 JSON 객체가 아닙니다.", status)
    fields, found = _objects(payload, status)
    if not found:
        raise _error(law.INVALID_RESPONSE, "응답에 조약 필드가 없습니다.", status)
    row = {name: fields.get(name, "") for name in FIELD_NAMES}
    row.update({name: value for name, value in fields.items() if name not in row})
    return row


def _has_field_object(value: Any) -> bool:
    """값이나 목록 안에 조약 필드를 가진 객체가 있는지 본다."""
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if any(name in node for name in FIELD_NAMES):
                return True
        elif isinstance(node, list):
            pending.extend(node)
    return False


def _objects(payload: Mapping[str, Any], status: int) -> tuple[dict[str, Any], bool]:
    """조약 필드를 가진 객체들을 찾아 필드를 모으고 충돌을 검사한다.

    전문은 `조약내용` 안의 `조약내용`에, 나머지는 `조약기본정보`와 `추가정보` 안에 나뉘어 온다.
    다른 필드를 묶기만 한 객체는 값으로 담지 않고 안쪽의 필드만 담는다.
    """
    fields: dict[str, Any] = {}
    found = False
    pending: list[Any] = [payload]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if any(name in node for name in FIELD_NAMES):
                found = True
                for raw_name, raw_value in node.items():
                    if _has_field_object(raw_value):
                        continue
                    name = str(raw_name)
                    # 추가정보의 빈 칸은 글자 "null"로 온다.
                    value = "" if raw_value in (None, "null") else raw_value
                    if name == "조약내용":
                        value = _clean_text_value(value)
                    if name in fields:
                        if _same_value(fields[name], value) or value == "":
                            continue
                        if fields[name] == "":
                            fields[name] = value
                            continue
                        raise _error(
                            law.INVALID_RESPONSE, "응답의 같은 필드가 서로 다릅니다.", status
                        )
                    fields[name] = value
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return fields, found


def _same_value(left: Any, right: Any) -> bool:
    """같은 값이거나 숫자와 그 글자 모양이면 같은 값으로 본다."""
    if left == right:
        return True
    pair = (left, right)
    return (
        any(isinstance(item, int) and not isinstance(item, bool) for item in pair)
        and all(isinstance(item, (int, str)) and not isinstance(item, bool) for item in pair)
        and str(left) == str(right)
    )


def _clean_text_value(value: Any) -> Any:
    """조약내용의 글자나 글자 목록을 다듬는다."""
    if isinstance(value, list):
        return [_clean_text_value(item) for item in value]
    return _clean_text(value) if isinstance(value, str) else value


def _clean_text(value: str) -> str:
    """알려진 HTML 태그와 줄바꿈 표기만 다듬고 나머지 글은 그대로 둔다."""
    if not (_HTML_TAG.search(value) or _HTML_ENTITY.search(value)):
        return value
    text = _HTML_BLOCK_TAG.sub("\n", value)
    text = _HTML_TAG.sub("", _HTML_CELL_END.sub(" ", text))
    text = html.unescape(text)
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _has_text(value: Any) -> bool:
    """조약내용(글자나 글자의 목록)에 글이 있는지 확인한다."""
    if isinstance(value, list):
        return any(_has_text(item) for item in value)
    return isinstance(value, str) and bool(value.strip())
