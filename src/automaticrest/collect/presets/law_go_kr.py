"""국가법령정보 프리셋 — 법령·판례·행정규칙·자치법규·법령해석례 목록 검색 수집.

받은 자료를 쓸 때는 출처를 표시한다. 요청을 보내는 IP나 도메인을 등록해야 한다.
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    ascii_int,
    check_page_echo,
    check_page_limit,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    pages_for,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)

SERVICE = "law"
BASE_URL = "https://www.law.go.kr/DRF"
SEARCH_PATH = "/lawSearch.do"
KEY_ENV_VAR = "AUTOMATICREST_LAW_OC"
KEY_PARAM = "OC"
TARGET_PARAM = "target"
TYPE_PARAM = "type"
PAGE_PARAM = "page"
DISPLAY_PARAM = "display"
QUERY_PARAM = "query"
SEARCH_PARAM = "search"
SORT_PARAM = "sort"
TOTAL_COUNT = "totalCnt"
#: 모든 요청에 붙이는 출력 형태(문서: type=JSON).
OUTPUT_TYPE = "JSON"

HTTP_OK = 200
#: 응답을 해석할 수 없거나 정해진 모양이 아닐 때의 오류 코드.
INVALID_RESPONSE = "invalid-response"
#: 인증값(OC)에 등록된 서버 IP·도메인이 없어 거부당했을 때의 오류 코드.
ACCESS_DENIED = "access-denied"
_UNREADABLE_RESPONSE = "응답을 해석하지 못했습니다."
_DENIED = "인증에 실패했습니다."

#: 목록 검색 대상 다섯 가지(문서의 `target` 값).
TARGETS = ("law", "prec", "admrul", "ordin", "expc")
#: 응답에서 행 목록을 싣는 키 — 자치법규(`ordin`) 응답도 행을 `law` 아래에 둔다.
ROW_KEYS = {"law": "law", "prec": "prec", "admrul": "admrul", "ordin": "law", "expc": "expc"}
#: 검색범위 — 1은 이름, 2는 본문, 판례(`prec`)만 3은 참조판례.
SEARCH_SCOPES = (1, 2)
PREC_SEARCH_SCOPES = (1, 2, 3)
MIN_DISPLAY = 1
MAX_DISPLAY = 100
DEFAULT_DISPLAY = 100
#: 이 파일이 채우는 인자들. `filters`로 덮어쓸 수 없다.
RESERVED_PARAMS = frozenset(
    {
        KEY_PARAM,
        TARGET_PARAM,
        TYPE_PARAM,
        PAGE_PARAM,
        DISPLAY_PARAM,
        QUERY_PARAM,
        SEARCH_PARAM,
        SORT_PARAM,
    }
)
#: `filters` 키에 쓸 수 있는 글자(ASCII 영문·숫자).
_FILTER_KEY = re.compile(r"[\dA-Za-z]+", re.ASCII)


@dataclass(frozen=True)
class _Page:
    """응답 한 쪽에서 읽은 행 목록과 전체 건수, 되돌려받은 쪽 번호."""

    rows: list[dict[str, Any]]
    total_count: int | None
    page_no: int | None = None


class LawClient:
    """국가법령정보 공동활용 목록 검색 API를 표준 라이브러리만으로 호출한다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_LAW_OC` 환경 변수를 읽는다.
    open.law.go.kr에서 신청한 OC는 사용할 서버의 IP·도메인을 등록해야 쓸 수 있다.
    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC를 정하고 전송·간격 제한 도구를 준비한다."""
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout은 0보다 큰 유한한 숫자여야 합니다.")
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 끝자리도 보이지 않게 모두 가린다."""
        return f"LawClient(oc={MASK})"

    def search(
        self,
        target: str,
        *,
        query: str | None = None,
        search_scope: int | None = None,
        sort: str | None = None,
        display: int = DEFAULT_DISPLAY,
        max_rows: int | None = None,
        filters: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """`target` 목록을 `page` 1부터 `totalCnt`까지 모아 돌려준다.

        `search_scope`는 1(이름)·2(본문)이고 `prec`는 3(참조판례)도 받는다.
        `filters`는 대상별 추가 조건이다.
        빈 쪽이 오면 멈추고, `max_rows`를 주면 그만큼만 모은다. 쪽 경계에서 겹친 행은
        한 번만 담고, 다음 쪽이 앞쪽 행만 다시 담으면 `ApiError`를 낸다. 받을 쪽이 상한을
        넘으면 `TooManyPagesError`를 내고, 행이 있는 쪽의 쪽 번호가 요청한 값과 다르면
        `ApiError`를 낸다.
        """
        name = _check_target(target)
        size = _check_display(display)
        limit = None if max_rows is None else _positive(max_rows, "max_rows")
        base = _base_params(name, query, search_scope, sort, size, filters)
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        duplicates = 0
        page_no = 1
        while True:
            page = self._fetch(name, {**base, PAGE_PARAM: str(page_no)})
            check_page_echo(SERVICE, "page", page_no, page.page_no, has_rows=bool(page.rows))
            # 빈 객체도 한 자리를 차지하므로 쪽을 넘길 때는 남기고 결과에서만 뺀다.
            real_rows = [row for row in page.rows if row]
            # 쪽 경계에서 같은 행이 다시 오면 한 번만 담는다.
            # 행이 많아도 느려지지 않게, 앞쪽 행은 글로 바꾼 값으로 견준다.
            marks = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in real_rows]
            new_rows = [row for row, mark in zip(real_rows, marks, strict=True) if mark not in seen]
            seen.update(marks)
            if real_rows and not new_rows:
                message = "다음 쪽이 앞쪽과 같은 행만 담고 있습니다."
                raise ApiError(SERVICE, INVALID_RESPONSE, message)
            duplicates += len(real_rows) - len(new_rows)
            rows.extend(new_rows)
            if limit is not None and len(rows) >= limit:
                return rows[:limit]
            if not page.rows or page.total_count is None:
                return rows
            last_page = pages_for(page.total_count, size)
            if page_no >= last_page and (
                not duplicates or not real_rows or len(rows) >= page.total_count
            ):
                return rows
            next_page = page_no + 1
            if limit is not None:
                last_page = min(last_page, pages_for(limit, size))
            # 겹쳐 받은 행 몫으로 더 받는 쪽은 next_page만 상한을 넘지 않으면 된다.
            check_page_limit(SERVICE, next_page, last_page)
            page_no = next_page

    def _fetch(self, target: str, params: Mapping[str, str]) -> _Page:
        """한 쪽을 요청하고, 오류의 글과 받은 행에서 OC 값을 가린다."""
        with masked_errors(self._api_key.secret):
            url = self._url(params)
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            page = _page_from_body(body, status, target)
        return replace(page, rows=mask_secret_in_rows(page.rows, self._api_key.secret))

    def _url(self, params: Mapping[str, str]) -> str:
        """OC를 붙인 목록 검색 주소를 만든다."""
        query = {KEY_PARAM: self._api_key.secret, **params}
        return f"{BASE_URL}{SEARCH_PATH}?{urllib.parse.urlencode(query)}"


def collect_law(
    out_dir: Path,
    target: str,
    *,
    query: str | None = None,
    search_scope: int | None = None,
    sort: str | None = None,
    max_rows: int | None = None,
    filters: Mapping[str, str] | None = None,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """`target` 목록 검색 결과를 `law_{target}.csv`로 저장하고 그 경로를 돌려준다."""
    name = _check_target(target)
    client = LawClient(oc, transport=transport, limiter=limiter)
    rows = client.search(
        name,
        query=query,
        search_scope=search_scope,
        sort=sort,
        max_rows=max_rows,
        filters=filters,
    )
    return write_rows_csv(rows, Path(out_dir) / f"law_{name}.csv")


def _base_params(
    target: str,
    query: str | None,
    search_scope: int | None,
    sort: str | None,
    display: int,
    filters: Mapping[str, str] | None,
) -> dict[str, str]:
    """target·출력 형태·건수와 검색 조건을 요청 인자로 만든다."""
    params = {TARGET_PARAM: target, TYPE_PARAM: OUTPUT_TYPE, DISPLAY_PARAM: str(display)}
    _add_text(params, QUERY_PARAM, query)
    _add_text(params, SORT_PARAM, sort)
    if search_scope is not None:
        params[SEARCH_PARAM] = str(_check_scope(search_scope, target))
    params.update(_filter_params(filters))
    return params


def _add_text(params: dict[str, str], name: str, value: str | None) -> None:
    """문자열 조건을 앞뒤 공백만 다듬어 넣는다(빈 값은 넣지 않는다)."""
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f"{name}는 문자열이어야 합니다.")
    cleaned = value.strip()
    if cleaned:
        params[name] = cleaned


def _filter_params(filters: Mapping[str, str] | None) -> dict[str, str]:
    """대상별 추가 조건을 확인해 요청 인자로 만든다(빈 값은 보내지 않는다)."""
    if filters is None:
        return {}
    params: dict[str, str] = {}
    for name, value in filters.items():
        if not isinstance(name, str) or _FILTER_KEY.fullmatch(name) is None:
            raise ValueError(f"filters 키는 ASCII 영문·숫자만 쓸 수 있습니다: {name!r}")
        if name in RESERVED_PARAMS:
            raise ValueError(f"filters로 {name}을(를) 덮어쓸 수 없습니다.")
        if not isinstance(value, str):
            raise ValueError(f"filters[{name!r}] 값은 문자열이어야 합니다.")
        cleaned = value.strip()
        if cleaned:
            params[name] = cleaned
    return params


def _check_target(target: str) -> str:
    """target이 다섯 가지 중 하나인지 확인하고 다듬어 돌려준다."""
    token = target.strip() if isinstance(target, str) else ""
    if token not in TARGETS:
        raise ValueError(f"target은 {', '.join(TARGETS)} 중 하나여야 합니다.")
    return token


def _check_display(display: int) -> int:
    """한 쪽에 받을 건수가 1~100인지 확인한다(참·거짓과 다른 형은 거부)."""
    if isinstance(display, bool) or not isinstance(display, int):
        raise ValueError(f"display는 {MIN_DISPLAY}~{MAX_DISPLAY} 사이의 정수여야 합니다.")
    if not MIN_DISPLAY <= display <= MAX_DISPLAY:
        raise ValueError(f"display는 {MIN_DISPLAY}~{MAX_DISPLAY} 사이여야 합니다.")
    return display


def _check_scope(search_scope: int, target: str = "") -> int:
    """대상별 검색범위가 정수인지 확인한다(`1.0`도 거부)."""
    scopes = PREC_SEARCH_SCOPES if target == "prec" else SEARCH_SCOPES
    if (
        isinstance(search_scope, bool)
        or not isinstance(search_scope, int)
        or search_scope not in scopes
    ):
        if target == "prec":
            raise ValueError("search_scope는 1(이름)·2(본문)·3(참조판례)이어야 합니다.")
        first, second = SEARCH_SCOPES
        raise ValueError(f"search_scope는 {first}(이름)·{second}(본문)이어야 합니다.")
    return search_scope


def _positive(value: int, label: str) -> int:
    """1 이상의 정수인지 확인한다(참·거짓과 다른 형은 거부)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label}는 1 이상의 정수여야 합니다.")
    return value


def _page_from_body(body: bytes, status: int, target: str) -> _Page:
    """응답 본문을 한 쪽으로 푼다. 오류 모양이거나 해석할 수 없으면 `ApiError`."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        raise _http_error(payload, status)
    if payload is None:
        if _error_page(body):
            raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
        envelope = _xml_envelope_text(body)
        if envelope is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    envelope = _envelope_text(payload) or _nested_envelope_text(payload)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    return _page(payload, target, status)


def _http_error(payload: Mapping[str, Any] | None, status: int) -> ApiError:
    """HTTP 오류를 상태 코드로 만들고, 본문에 인증 실패 글이 있으면 그 글을 싣는다."""
    envelope = None if payload is None else _envelope_text(payload)
    return ApiError(SERVICE, str(status), envelope or _UNREADABLE_RESPONSE, status=status)


def _envelope_text(payload: Mapping[str, Any]) -> str | None:
    """인증 실패 응답(`result`·`msg`)이면 두 글을 이어 돌려주고, 아니면 `None`."""
    result = payload.get("result")
    msg = payload.get("msg")
    if not isinstance(result, str) or not isinstance(msg, str):
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _UNREADABLE_RESPONSE


def _nested_envelope_text(payload: Mapping[str, Any]) -> str | None:
    """`Response` 아래에 겹쳐 온 인증 실패 응답(`result`·`msg`)이면 두 글을 이어 돌려준다."""
    nested = payload.get("Response")
    return _envelope_text(nested) if isinstance(nested, Mapping) else None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "<body", "error500")
    )


def _xml_envelope_text(body: bytes) -> str | None:
    """XML 오류 응답의 `result`·`msg`를 읽는다."""
    try:
        root = ElementTree.fromstring(body)
    except (ElementTree.ParseError, ValueError, LookupError):
        return None
    result = root.findtext(".//result")
    msg = root.findtext(".//msg")
    if result is None or msg is None:
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _UNREADABLE_RESPONSE


def _page(payload: Mapping[str, Any], target: str, status: int) -> _Page:
    """최상위 검색 결과에서 행 목록과 전체 건수를 꺼낸다."""
    row_key = ROW_KEYS[target]
    section = _find_section(payload, row_key)
    if section is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 검색 결과가 없습니다.", status=status)
    total = _int_field(section, TOTAL_COUNT, status)
    page_no = _int_field(section, PAGE_PARAM, status)
    if row_key not in section and total is not None and total > 0:
        message = f"응답에서 행 목록({row_key})을 찾지 못했습니다."
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)
    return _Page(rows=_rows(section.get(row_key), status), total_count=total, page_no=page_no)


def _find_section(payload: Mapping[str, Any], row_key: str) -> dict[str, Any] | None:
    """겹쳐 온 값 가운데 행 키나 totalCnt를 가진 dict를 찾는다.

    행 키를 가진 쪽을 전체 건수만 가진 쪽보다 먼저 고른다.
    """
    total_only: dict[str, Any] | None = None
    # 목록이 한 겹 더 안쪽에 오면 바깥의 전체 건수와 쪽 번호를 이어 쓴다.
    stack: list[tuple[Any, dict[str, Any]]] = [(payload, {})]
    while stack:
        node, outer = stack.pop()
        if isinstance(node, dict):
            if row_key in node:
                return {**outer, **{str(key): item for key, item in node.items()}}
            if TOTAL_COUNT in node:
                if total_only is None:
                    total_only = node
                outer = {key: node[key] for key in (TOTAL_COUNT, PAGE_PARAM) if key in node}
            stack.extend((item, outer) for item in reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend((item, outer) for item in reversed(node))
    if total_only is None:
        return None
    return {str(key): item for key, item in total_only.items()}


def _int_field(section: Mapping[str, Any], name: str, status: int) -> int | None:
    """숫자여야 하는 필드를 읽는다. 없으면 `None`, 형식이 틀리면 `invalid-response`."""
    if name not in section:
        return None
    value = section[name]
    if isinstance(value, bool):
        raise _invalid_number(name, status)
    if isinstance(value, int):
        if value < 0:
            raise _invalid_number(name, status)
        return value
    if isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None:
            return number
    raise _invalid_number(name, status)


def _invalid_number(name: str, status: int) -> ApiError:
    """숫자가 아닌 값(전각 숫자 등)을 만났을 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, f"{name}이(가) 숫자가 아닙니다.", status=status)


def _rows(value: Any, status: int) -> list[dict[str, Any]]:
    """행 목록을 꺼낸다. 한 건이 dict로 오면 감싸고, 빈 객체도 쪽을 판단할 때까지 둔다."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return []
    if isinstance(value, dict):
        return [_row(value, status)]
    if not isinstance(value, list):
        raise ApiError(SERVICE, INVALID_RESPONSE, "행 목록이 배열이 아닙니다.", status=status)
    return [_row(item, status) for item in value]


def _row(value: Any, status: int) -> dict[str, Any]:
    """행 하나를 문자열 키 dict로 바꾼다. 객체가 아니면 `invalid-response`."""
    if not isinstance(value, dict):
        message = "행 목록에 객체가 아닌 값이 있습니다."
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)
    return {str(key): item for key, item in value.items()}
