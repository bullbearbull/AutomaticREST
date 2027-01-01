"""국가법령정보 법령해석·특별행정심판재결례 단건 수집."""

from __future__ import annotations

import math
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
from automaticrest.collect.presets.html_text import clean_text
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

# 본문이 아닌 주석·스크립트·스타일은 닫힌 것만 통째로 뺀다.
_HTML_DROP = re.compile(r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
# 끝의 `;`가 빠진 빈칸 표기.
_BARE_SPACE = re.compile(r"&nbsp(?![A-Za-z0-9;])")
# 코드·일자·일시·번호로 끝나는 필드는 숫자로 와도 글로 바꿔 받는다.
_PLAIN_NUMBER_SUFFIXES = ("코드", "일자", "일시", "번호")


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
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout은 0보다 큰 숫자여야 합니다.")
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
            if status == 404 and (
                not body.strip()
                or _empty_target(payload, name)
                or _not_found_item(body, payload, name)
            ):
                return None
            if status != HTTP_OK:
                _raise_http_error(body, payload, status)
            envelope = _response_envelope(body, payload)
            if envelope is not None:
                raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
            if _not_found_item(body, payload, name):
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
    candidates: list[Mapping[str, Any]] = []

    def collect(value: object) -> None:
        if isinstance(value, Mapping):
            candidates.append(value)
            collect(value.get("Response"))
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(payload)
    for candidate in candidates:
        envelope = _envelope_text(candidate)
        if envelope is not None:
            return envelope
        # JSON에서도 result·msg 한쪽만 온 오류 응답을 인증 실패로 읽는다.
        parts = [candidate.get(name) for name in ("result", "msg")]
        texts = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
        if texts and all(part is None or isinstance(part, str) for part in parts):
            fields = frozenset(name for item in SERVICES.values() for name in item.fields)
            if not _has_filled_record(payload, fields):
                return " ".join(texts)
    if candidates:
        return None
    root = _xml_root(body)
    if root is None or root.tag != "Response":
        return None
    result = root.findtext("result")
    msg = root.findtext("msg")
    if not isinstance(result, str) and not isinstance(msg, str):
        return None
    parts = [part.strip() for part in (result, msg) if isinstance(part, str)]
    return " ".join(part for part in parts if part) or _UNREADABLE


def _xml_root(body: bytes) -> ElementTree.Element | None:
    """본문이 XML 문서면 뿌리 요소를 돌려준다."""
    text = body.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text.startswith(b"<"):
        return None
    try:
        return ElementTree.fromstring(text)
    except (ElementTree.ParseError, ValueError, LookupError):
        # 다루지 못하는 인코딩을 적은 문서도 XML로 읽지 못한 것으로 본다.
        return None


def _not_found_item(body: bytes, payload: object, target: str | None = None) -> bool:
    """항목이 없다는 안내만 왔는지 본다. 실제 항목이 함께 있으면 안내로 보지 않는다."""
    if isinstance(payload, (Mapping, list)):
        services = SERVICES.values() if target is None else (SERVICES[target],)
        if _has_filled_record(
            payload, frozenset(name for item in services for name in item.fields)
        ):
            return False
        # 안내 옆에 모르는 자료가 함께 왔으면 없는 항목으로 여기지 않는다.
        if _data_beside_notice(payload):
            return False
        return _only_no_item_notices(payload)
    root = _xml_root(body)
    if root is None or root.tag != _NO_ITEM_KEY or len(root) != 0:
        return False
    text = (root.text or "").strip()
    return not text or _NO_ITEM_NOTICE.search(text) is not None


def _data_beside_notice(payload: object) -> bool:
    """어느 깊이에서든 안내 칸 옆에 비지 않은 객체나 목록이 있는지 본다."""
    if isinstance(payload, list):
        return any(_data_beside_notice(item) for item in payload)
    if not isinstance(payload, Mapping):
        return False
    if _NO_ITEM_KEY in payload and any(
        name != _NO_ITEM_KEY and isinstance(item, (Mapping, list)) and _filled(item)
        for name, item in payload.items()
    ):
        return True
    return any(_data_beside_notice(item) for item in payload.values())


def _only_no_item_notices(payload: object) -> bool:
    """안내 칸이 하나 이상 있고, 모두 비었거나 항목이 없다는 말인지 본다."""
    values: list[object] = []

    def collect(value: object) -> None:
        if isinstance(value, Mapping):
            for name, item in value.items():
                if str(name) == _NO_ITEM_KEY:
                    values.append(item)
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(payload)
    texts: list[str] = []
    for value in values:
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            texts.extend(value)
        else:
            return False
    return bool(values) and all(
        not text.strip() or _NO_ITEM_NOTICE.search(text.strip()) is not None for text in texts
    )


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return re.match(r"<html[\s>]", text) is not None and any(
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
        row[name] = _field_text(
            values.get(name, []),
            status,
            number=name == service.number,
            plain_number=name != service.number and name.endswith(_PLAIN_NUMBER_SUFFIXES),
        )
    returned = read_int(row[service.number])
    if row[service.number] and (returned is None or returned != item_id):
        raise _invalid(status)
    for name in values:
        if name not in known:
            row[name] = _field_text(
                values[name], status, plain_number=name.endswith(_PLAIN_NUMBER_SUFFIXES)
            )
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


def _field_text(
    values: list[Any], status: int, *, number: bool = False, plain_number: bool = False
) -> str:
    """여러 곳에서 온 같은 필드를 하나의 글로 합친다."""
    texts = [_text(value, status, number=number, plain_number=plain_number) for value in values]
    present = [text for text in texts if text]
    if not present:
        return ""
    if any(text != present[0] for text in present[1:]):
        raise _invalid(status)
    return present[0]


def _text(value: object, status: int, *, number: bool = False, plain_number: bool = False) -> str:
    """문자열·문자열 목록·문자열 목록의 목록을 줄바꿈으로 잇는다. 빈 조각은 빈 줄이다."""
    if value is None:
        return ""
    as_number = number or plain_number
    if as_number and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return _ruling_text(value)
    if not isinstance(value, list):
        raise _invalid(status)
    parts: list[str] = []
    for item in value:
        if isinstance(item, list) and all(part is None or isinstance(part, str) for part in item):
            parts.extend("" if part is None else _ruling_text(part) for part in item)
        elif item is None or isinstance(item, str):
            parts.append("" if item is None else _ruling_text(item))
        elif as_number and isinstance(item, int) and not isinstance(item, bool):
            parts.append(str(item))
        else:
            raise _invalid(status)
    return "\n".join(parts)


def _ruling_text(value: str) -> str:
    """주석과 스크립트·스타일을 빼고 줄바꿈과 빈칸 표기를 맞춘 뒤 HTML 표기를 다듬는다."""
    text = _HTML_DROP.sub("", value)
    text = _BARE_SPACE.sub("&nbsp;", text)
    if text != value or "<" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return clean_text(text)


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
    if not values or not all(_empty_value(value) for value in values):
        return False
    # 빈 칸 옆에 값이 든 실제 항목이 함께 왔으면 없는 항목으로 여기지 않는다.
    return not _has_filled_record(payload, frozenset(SERVICES[target].fields))


def _has_filled_record(value: object, known: frozenset[str]) -> bool:
    """값 안에 비지 않은 알려진 필드를 가진 사전이 있는지 본다."""
    if isinstance(value, Mapping):
        if any(str(name) in known and _filled(item) for name, item in value.items()):
            return True
        return any(_has_filled_record(item, known) for item in value.values())
    if isinstance(value, list):
        return any(_has_filled_record(item, known) for item in value)
    return False


def _filled(value: object) -> bool:
    """값이 비지 않았는지 본다."""
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, Mapping):
        return any(_filled(item) for item in value.values())
    if isinstance(value, list):
        return any(_filled(item) for item in value)
    return False


def _empty_value(value: object) -> bool:
    """빈 값·빈 목록·빈 사전과 그 안의 빈 값만 있는지 본다."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    if value == [] or value == {}:
        return True
    if isinstance(value, Mapping):
        return all(_empty_value(item) for item in value.values())
    if isinstance(value, list):
        return all(_empty_value(item) for item in value)
    return False


def _invalid(status: int = HTTP_OK) -> ApiError:
    """정해진 응답 형식이 아닐 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, _INVALID, status=status)
