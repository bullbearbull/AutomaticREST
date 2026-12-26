"""국가법령정보 법령해석·특별행정심판재결례 단건 수집."""

from __future__ import annotations

import html
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    decode_json,
    mask_secret_in_rows,
    masked_errors,
    read_int,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_PARAM,
    OUTPUT_TYPE,
    SERVICE,
    _envelope_text,
)
from automaticrest.collect.presets.law_go_kr import KEY_ENV_VAR as LAW_KEY_ENV_VAR

KEY_ENV_VAR = LAW_KEY_ENV_VAR
RULING_PATH = "/lawService.do"
TARGET_PARAM = "target"
ID_PARAM = "ID"
TYPE_PARAM = "type"
SOURCE = "법제처 국가법령정보센터"
_RESERVED = frozenset({"대상", "본문상태", "출처"})
_UNREADABLE = "응답을 해석하지 못했습니다."
_INVALID = "응답 형식이 올바르지 않습니다."
_DENIED = "인증에 실패했습니다."
_NO_ITEM_KEY = "Law"
# 가운데에 기관과 자료의 이름이 온다. "해양안전심판원 특별행정심판재결례"처럼 길 수 있다.
_NO_ITEM_NOTICE = re.compile(r"일치하는\s*[^.]{0,40}(?:이|가)\s*없습니다")
_HTML_BLOCK = (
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
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "blockquote",
)
#: 그림(`img`)은 `html_text.py`처럼 지우지 않고 그대로 둔다.
_HTML_INLINE = (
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
)
_HTML_CELL_END = re.compile(r"</\s*t[dh]\s*>", re.IGNORECASE)
_HTML_BLOCK_TAG = re.compile(r"</?(?:" + "|".join(_HTML_BLOCK) + r")\b[^>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(
    r"</?(?:" + "|".join(_HTML_BLOCK + _HTML_INLINE) + r")\b[^>]*>",
    re.IGNORECASE,
)
_HTML_ENTITY = re.compile(r"&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")


@dataclass(frozen=True)
class _Service:
    """서비스별 번호 필드와 출력 필드 순서."""

    number: str
    fields: tuple[str, ...]
    main_fields: tuple[str, ...]
    excluded: frozenset[str] = frozenset()


SERVICES: dict[str, _Service] = {
    "moelCgmExpc": _Service(
        "법령해석일련번호",
        (
            "법령해석일련번호",
            "안건명",
            "안건번호",
            "해석일자",
            "해석기관코드",
            "해석기관명",
            "질의기관코드",
            "질의기관명",
            "관리기관코드",
            "등록일시",
            "질의요지",
            "회답",
            "이유",
            "관련법령",
            "데이터기준일시",
        ),
        ("회답",),
    ),
    "molitCgmExpc": _Service(
        "법령해석일련번호",
        (
            "법령해석일련번호",
            "대분류",
            "중분류",
            "소분류",
            "안건명",
            "안건번호",
            "해석일자",
            "해석기관코드",
            "해석기관명",
            "질의기관코드",
            "질의기관명",
            "관리기관코드",
            "등록일시",
            "질의요지",
            "회답",
            "이유",
            "관련법령",
            "데이터기준일시",
        ),
        ("회답",),
    ),
    "ttSpecialDecc": _Service(
        "특별행정심판재결례일련번호",
        (
            "특별행정심판재결례일련번호",
            "사건명",
            "사건번호",
            "청구번호",
            "처분일자",
            "의결일자",
            "처분청",
            "재결청",
            "재결례유형명",
            "재결례유형코드",
            "세목",
            "재결요지",
            "따른결정",
            "참조결정",
            "주문",
            "청구취지",
            "이유",
            "관련법령",
            "데이터기준일시",
        ),
        ("이유", "주문"),
    ),
    "kmstSpecialDecc": _Service(
        "특별행정심판재결례일련번호",
        (
            "특별행정심판재결례일련번호",
            "사건명",
            "사건번호",
            "처분일자",
            "의결일자",
            "처분청",
            "재결청",
            "재결례유형명",
            "재결례유형코드",
            "재결번호",
            "주문",
            "청구취지",
            "이유",
            "사고유형",
            "선박유형",
            "해심위치",
            "재심청구안내",
            "별지",
            "의결종류",
            "재결위원회",
            "데이터기준일시",
        ),
        ("이유", "주문"),
        frozenset({"해양사고관련자", "심판관"}),
    ),
}
TARGETS = tuple(SERVICES)


class RulingClient:
    """법령해석·재결례 단건 API를 표준 라이브러리만으로 호출한다.

    해양사고관련자와 심판관은 개인에 관한 필드이므로 행·파일·오류에 넣지 않는다.
    """

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC와 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 보이지 않게 가린다."""
        return f"RulingClient(oc={MASK})"

    def ruling(self, target: str, item_id: int | str) -> dict[str, str] | None:
        """한 항목을 행으로 돌려준다. 서비스가 명시적으로 비었으면 `None`을 준다."""
        name = _check_target(target)
        number = _check_item_id(item_id)
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(self._url(name, number), self._timeout)
            payload = decode_json(body)
            if status == 404 and (not body.strip() or _empty_target(payload, name)):
                return None
            if status != HTTP_OK:
                _raise_http_error(body, payload, status)
            envelope = _response_envelope(body, payload)
            if envelope is not None:
                raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
            if _not_found_item(body, payload):
                return None
            if payload is None and _error_page(body):
                raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
            row = _row_from_payload(payload, name, number, status)
        if row is None:
            return None
        return mask_secret_in_rows([row], self._api_key.secret)[0]

    def _url(self, target: str, item_id: int) -> str:
        """OC와 단건 조건을 붙인 주소를 만든다."""
        query = {
            KEY_PARAM: self._api_key.secret,
            TARGET_PARAM: target,
            ID_PARAM: str(item_id),
            TYPE_PARAM: OUTPUT_TYPE,
        }
        return f"{BASE_URL}{RULING_PATH}?{urllib.parse.urlencode(query)}"


def collect_rulings(
    out_dir: Path,
    target: str,
    ids: Iterable[int | str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """번호를 한 번씩 받아 `<target>.csv`로 저장하고 경로를 돌려준다."""
    name = _check_target(target)
    numbers = _check_ids(ids)
    client = RulingClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, str]] = []
    missing: list[int] = []
    for number in numbers:
        row = client.ruling(name, number)
        if row is None:
            missing.append(number)
        else:
            rows.append(row)
    path = write_rows_csv(rows, Path(out_dir) / f"{name}.csv")
    if missing:
        print("찾지 못한 항목: " + ", ".join(str(number) for number in missing), file=sys.stderr)
    return path


def _check_target(target: str) -> str:
    """지원하는 target인지 확인한다."""
    token = target.strip() if isinstance(target, str) else ""
    if token not in SERVICES:
        raise ValueError("지원하지 않는 target입니다.")
    return token


def _check_item_id(item_id: int | str) -> int:
    """양의 정수 번호인지 확인한다."""
    number = read_int(item_id)
    if number is None or number < 1:
        raise ValueError("항목 번호는 양의 정수여야 합니다.")
    return number


def _check_ids(ids: Iterable[int | str]) -> list[int]:
    """번호 목록을 먼저 확인하고 중복을 없앤다."""
    if isinstance(ids, (str, bytes)):
        raise ValueError("항목 번호 목록이어야 합니다.")
    try:
        values = list(ids)
    except TypeError:
        raise ValueError("항목 번호 목록이어야 합니다.") from None
    if not values:
        raise ValueError("항목 번호 목록이 비어 있습니다.")
    return list(dict.fromkeys(_check_item_id(value) for value in values))


def _raise_http_error(body: bytes, payload: object, status: int) -> None:
    """HTTP 오류를 인증 오류 또는 상태 코드 오류로 바꾼다."""
    envelope = _response_envelope(body, payload)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    raise ApiError(SERVICE, str(status), _UNREADABLE, status=status)


def _response_envelope(body: bytes, payload: object) -> str | None:
    """인증 실패 응답(`result`·`msg`)이면 두 글을 이어 돌려준다."""
    if isinstance(payload, Mapping):
        envelope = _envelope_text(payload)
        if envelope is not None:
            return envelope
        nested = payload.get("Response")
        return _envelope_text(nested) if isinstance(nested, Mapping) else None
    root = _xml_root(body)
    if root is None or root.tag != "Response":
        return None
    result = root.findtext("result")
    msg = root.findtext("msg")
    if not isinstance(result, str) or not isinstance(msg, str):
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _UNREADABLE


def _xml_root(body: bytes) -> ElementTree.Element | None:
    """본문이 XML 문서면 뿌리 요소를 돌려준다."""
    text = body.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text.startswith(b"<"):
        return None
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None


def _not_found_item(body: bytes, payload: object) -> bool:
    """항목이 없다는 안내만 왔는지 본다."""
    if isinstance(payload, Mapping):
        value = payload.get(_NO_ITEM_KEY)
        if not isinstance(value, str):
            return False
        text = value.strip()
        return not text or _NO_ITEM_NOTICE.search(text) is not None
    root = _xml_root(body)
    if root is None or root.tag != _NO_ITEM_KEY or len(root) != 0:
        return False
    text = (root.text or "").strip()
    return not text or _NO_ITEM_NOTICE.search(text) is not None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "<body", "error500")
    )


def _row_from_payload(
    payload: object, target: str, item_id: int, status: int
) -> dict[str, str] | None:
    """서로 다른 겹침에서 행을 찾고 필드 순서대로 평탄화한다."""
    if _empty_target(payload, target):
        return None
    service = SERVICES[target]
    known = frozenset(service.fields)
    records = _record_mappings(payload, known, status)
    if not records:
        raise _invalid(status)
    values: dict[str, list[Any]] = {}
    for record in records:
        for name, value in record.items():
            if name in service.excluded:
                continue
            if name in known or not _has_record(value, known):
                values.setdefault(name, []).append(value)
    if any(name in _RESERVED for name in values):
        raise _invalid(status)

    row: dict[str, str] = {"대상": target}
    for name in service.fields:
        row[name] = _field_text(values.get(name, []), status, number=name == service.number)
    returned = read_int(row[service.number])
    if row[service.number] and (returned is None or returned != item_id):
        raise _invalid(status)
    for name in values:
        if name not in known:
            row[name] = _field_text(values[name], status)
    row["본문상태"] = "있음" if any(row[name].strip() for name in service.main_fields) else "없음"
    row["출처"] = SOURCE
    return row


def _record_mappings(payload: object, known: frozenset[str], status: int) -> list[dict[str, Any]]:
    """이름이 알려진 필드를 직접 담은 사전을 모두 찾는다."""
    records: list[dict[str, Any]] = []

    def walk(value: object) -> None:
        if isinstance(value, Mapping):
            record = {str(name): item for name, item in value.items()}
            if any(name in known for name in record):
                records.append(record)
            for item in record.values():
                walk(item)
        elif isinstance(value, list):
            before = len(records)
            for item in value:
                walk(item)
            if len(records) > before and any(
                not isinstance(item, (Mapping, list)) for item in value
            ):
                raise _invalid(status)

    walk(payload)
    return records


def _has_record(value: object, known: frozenset[str]) -> bool:
    """값 안에 알아보는 필드를 가진 사전이 있는지 본다."""
    if isinstance(value, Mapping):
        if any(str(name) in known for name in value):
            return True
        return any(_has_record(item, known) for item in value.values())
    if isinstance(value, list):
        return any(_has_record(item, known) for item in value)
    return False


def _field_text(values: list[Any], status: int, *, number: bool = False) -> str:
    """여러 곳에서 온 같은 필드를 하나의 글로 합친다."""
    texts = [_text(value, status, number=number) for value in values]
    present = [text for text in texts if text]
    if not present:
        return ""
    if any(text != present[0] for text in present[1:]):
        raise _invalid(status)
    return present[0]


def _text(value: object, status: int, *, number: bool = False) -> str:
    """문자열·문자열 목록·문자열 목록의 목록을 줄바꿈으로 잇는다."""
    if value is None:
        return ""
    if number and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(_clean_text(item))
            elif isinstance(item, list) and all(isinstance(part, str) for part in item):
                parts.extend(_clean_text(part) for part in item)
            else:
                raise _invalid(status)
        return "\n".join(parts)
    raise _invalid(status)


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


def _empty_target(payload: object, target: str) -> bool:
    """target 아래가 명시적으로 비었는지 본다."""
    values: list[object] = []

    def walk(value: object) -> None:
        if isinstance(value, Mapping):
            for name, item in value.items():
                if str(name) == target:
                    values.append(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(payload)
    return bool(values) and all(_empty_value(value) for value in values)


def _empty_value(value: object) -> bool:
    """빈 값·빈 목록·빈 사전과 그 안의 빈 값만 있는지 본다."""
    if value is None or value == "" or value == [] or value == {}:
        return True
    if isinstance(value, Mapping):
        return all(_empty_value(item) for item in value.values())
    if isinstance(value, list):
        return all(_empty_value(item) for item in value)
    return False


def _invalid(status: int = HTTP_OK) -> ApiError:
    """정해진 응답 형식이 아닐 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, _INVALID, status=status)
