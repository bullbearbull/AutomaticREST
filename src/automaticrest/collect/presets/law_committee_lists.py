"""국가법령정보 프리셋 — 다섯 위원회 결정문 목록 검색."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Iterator, Mapping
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
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_ENV_VAR,
    KEY_PARAM,
    SEARCH_PATH,
    SERVICE,
    _envelope_text,
)

DISPLAY = 100
OUTPUT_TYPE = "JSON"
SOURCE = "법제처 국가법령정보센터"
#: JSON이 아닌 오류 안내(브라우저용 오류 문서)에 대한 인증 실패 글.
_DENIED = "인증에 실패했습니다."
_NO_DATE_ORDER = frozenset({"fsc", "nhrck"})

_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "ppc": (
        "개인정보보호위원회",
        (
            "결정문일련번호",
            "안건명",
            "의안번호",
            "회의종류",
            "결정구분",
            "의결일",
            "결정문상세링크",
        ),
    ),
    "nlrc": ("노동위원회", ("결정문일련번호", "제목", "사건번호", "등록일", "결정문상세링크")),
    "fsc": ("금융위원회", ("결정문일련번호", "안건명", "의결번호", "결정문상세링크")),
    "nhrck": (
        "국가인권위원회",
        ("결정문일련번호", "사건명", "사건번호", "의결일자", "데이터기준일시", "결정문상세링크"),
    ),
    "acr": (
        "국민권익위원회",
        (
            "결정문일련번호",
            "제목",
            "민원표시명",
            "의안번호",
            "회의종류",
            "결정구분",
            "의결일",
            "결정문상세링크",
        ),
    ),
}


class CommitteeListClient:
    """다섯 위원회의 결정문 목록을 한 검색 코드로 모은다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC와 전송 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 보이지 않게 가린다."""
        return f"CommitteeListClient(oc={MASK})"

    def search(
        self,
        target: str,
        query: str | None = None,
        in_text: bool = False,
        newest_first: bool = False,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        """위원회 결정문을 모든 쪽에서 모아 돌려준다."""
        name = _check_target(target)
        cleaned_query = _check_query(query)
        limit = _check_limit(max_rows)
        if newest_first and name in _NO_DATE_ORDER:
            raise ValueError("이 대상은 결정일 순서 정렬을 지원하지 않습니다.")
        params = {
            "target": name,
            "type": OUTPUT_TYPE,
            "display": str(DISPLAY),
            "search": "2" if in_text else "1",
        }
        if cleaned_query is not None:
            params["query"] = cleaned_query
        if newest_first:
            params["sort"] = "ddes"

        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        page_no = 1
        while True:
            raw_rows, total, echoed = self._fetch_page(name, {**params, "page": str(page_no)})
            check_page_echo(SERVICE, "page", page_no, echoed, has_rows=bool(raw_rows))
            for raw in raw_rows:
                row = _row(name, raw)
                signature = json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
                if signature not in seen:
                    seen.add(signature)
                    rows.append(row)
            if limit is not None and len(rows) >= limit:
                return mask_secret_in_rows(rows[:limit], self._api_key.secret)
            if not raw_rows or total is None or page_no * DISPLAY >= total:
                return mask_secret_in_rows(rows, self._api_key.secret)
            next_page = page_no + 1
            last_page = pages_for(total, DISPLAY)
            if limit is not None:
                last_page = min(last_page, pages_for(limit, DISPLAY))
            check_page_limit(SERVICE, next_page, last_page)
            page_no = next_page

    def _fetch_page(
        self, target: str, params: Mapping[str, str]
    ) -> tuple[list[Mapping[str, Any]], int | None, int | None]:
        """한 쪽을 받아 행·전체 건수·쪽 번호를 돌려준다."""
        fields = _TABLES[target][1]
        with masked_errors(self._api_key.secret):
            query = {KEY_PARAM: self._api_key.secret, **params}
            url = f"{BASE_URL}{SEARCH_PATH}?{urllib.parse.urlencode(query)}"
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            payload = _payload(body, status)
            section = _find_section(payload)
            total = _int_field(section, "totalCnt")
            page_no = _int_field(section, "page")
            raw_rows = _find_rows(payload, fields)
            if total is not None and total > 0 and not raw_rows:
                raise ApiError(
                    SERVICE,
                    INVALID_RESPONSE,
                    "응답에서 결정문 행을 찾지 못했습니다.",
                    status=status,
                )
            if total is None and not raw_rows:
                raise ApiError(
                    SERVICE,
                    INVALID_RESPONSE,
                    "응답에 검색 결과가 없습니다.",
                    status=status,
                )
        return raw_rows, total, page_no


def collect_committee_lists(
    out_dir: Path,
    target: str,
    *,
    query: str | None = None,
    in_text: bool = False,
    newest_first: bool = False,
    max_rows: int | None = None,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """위원회 결정문 목록을 `<target>_list.csv`로 저장한다."""
    name = _check_target(target)
    client = CommitteeListClient(oc, transport=transport, limiter=limiter)
    rows = client.search(name, query, in_text, newest_first, max_rows)
    return write_rows_csv(rows, Path(out_dir) / f"{name}_list.csv")


def _check_target(target: str) -> str:
    token = target.strip() if isinstance(target, str) else ""
    if token not in _TABLES:
        raise ValueError("지원하지 않는 위원회 대상입니다.")
    return token


def _check_query(query: str | None) -> str | None:
    if query is None:
        return None
    if not isinstance(query, str):
        raise ValueError("검색어는 문자열이어야 합니다.")
    if "\n" in query or "\r" in query:
        raise ValueError("검색어에는 줄바꿈을 쓸 수 없습니다.")
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("검색어는 비어 있을 수 없습니다.")
    return cleaned


def _check_limit(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("max_rows는 1 이상의 정수여야 합니다.")
    return value


def _payload(body: bytes, status: int) -> Mapping[str, Any]:
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = _xml_envelope_text(body) if payload is None else _json_envelope_text(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        message = _unreadable_message(body)
        if message is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    message = _json_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _json_envelope_text(payload: Mapping[str, Any]) -> str | None:
    """인증 실패 JSON의 `result`·`msg` 두 글을 이어 돌려준다. `Response` 아래 겹친 것도 읽는다."""
    message = _envelope_text(payload)
    if message is not None:
        return message
    nested = payload.get("Response")
    if isinstance(nested, Mapping):
        return _envelope_text(nested)
    return None


def _unreadable_message(body: bytes) -> str | None:
    """JSON이 아닌 HTTP 200 본문이 인증 실패 안내(XML 봉투·오류 문서)면 그 안내를 돌려준다."""
    message = _xml_envelope_text(body)
    if message is not None:
        return message
    if _error_page(body):
        return _DENIED
    return None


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


def _iter_objects(root: object) -> Iterator[Mapping[str, Any]]:
    pending: list[object] = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def _find_section(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    for node in _iter_objects(payload):
        if "totalCnt" in node or "page" in node:
            return node
    return {}


def _int_field(section: Mapping[str, Any], name: str) -> int | None:
    if name not in section:
        return None
    value = section[name]
    if isinstance(value, bool):
        raise ApiError(
            SERVICE, INVALID_RESPONSE, "응답의 숫자 필드가 올바르지 않습니다.", status=200
        )
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None:
            return number
    raise ApiError(SERVICE, INVALID_RESPONSE, "응답의 숫자 필드가 올바르지 않습니다.", status=200)


def _find_rows(payload: object, fields: tuple[str, ...]) -> list[Mapping[str, Any]]:
    """이름이 같은 행을 문서 순서대로 찾고 빈 껍질은 넘어간다."""
    if isinstance(payload, Mapping):
        nested: list[Mapping[str, Any]] = []
        for value in payload.values():
            nested.extend(_find_rows(value, fields))
        if nested:
            return nested
        if any(name in payload for name in fields):
            return [payload]
        return []
    if isinstance(payload, list):
        rows: list[Mapping[str, Any]] = []
        for item in payload:
            rows.extend(_find_rows(item, fields))
        return rows
    return []


def _cell(value: object) -> object:
    return "" if value is None else value


def _row(target: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    agency, fields = _TABLES[target]
    row: dict[str, Any] = {"대상": target, "기관명": agency}
    for name in fields:
        row[name] = _cell(raw.get(name))
    for name, value in raw.items():
        if name not in fields and name not in row:
            row[name] = _cell(value)
    row["출처"] = SOURCE
    return row
