"""헌법재판소 결정례 수집 — 목록과 결정 본문을 법제처 API에서 받는다."""

import datetime
import re
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    ApiError,
    RateLimiter,
    Transport,
    check_page_echo,
    check_page_limit,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    pages_for,
    write_rows_csv,
)
from automaticrest.collect.presets.html_text import clean_value
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    SERVICE,
    LawClient,
    _check_scope,
    _envelope_text,
    _int_field,
    _Page,
    _positive,
)

# fmt: off
DECISION_FIELDS = ("헌재결정례일련번호", "종국일자", "사건번호", "사건명", "사건종류명", "사건종류코드", "재판부구분코드", "판시사항", "결정요지", "전문", "참조조문", "참조판례", "심판대상조문")  # noqa: E501
LIST_FIELDS = {"헌재결정례일련번호", "종국일자", "사건번호", "사건명", "헌재결정례상세링크"}
KNOWN_FIELDS = frozenset(DECISION_FIELDS) | LIST_FIELDS | {"target", "키워드", "section", "totalCnt", "page"}  # noqa: E501
# fmt: on
TRIAL_NAMES = {"430201": "전원재판부", "430202": "지정재판부"}


class DetcClient(LawClient):
    def search(  # type: ignore[override]
        self,
        query: str | None = None,
        *,
        search_scope: int | None = None,
        decided_from: str | None = None,
        decided_to: str | None = None,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        """결정례 목록을 모든 쪽에 걸쳐 모은다."""
        params: dict[str, str] = {"target": "detc", "type": "JSON", "display": "100"}
        cleaned_query: str | None = None
        if query is not None:
            if not isinstance(query, str):
                raise ValueError("검색어는 문자열이어야 합니다.")
            cleaned_query = query.strip() or None
        if cleaned_query is not None:
            params["query"] = cleaned_query
            if search_scope is not None:
                params["search"] = str(_check_scope(search_scope))
        elif search_scope is not None:
            raise ValueError("검색 범위에는 검색어가 필요합니다.")
        if (decided_from is None) != (decided_to is None):
            raise ValueError("결정일은 시작과 끝을 함께 주어야 합니다.")
        if decided_from is not None:
            params["edYd"] = f"{_date(decided_from)}~{_date(decided_to or '')}"
        limit = None if max_rows is None else _positive(max_rows, "max_rows")
        rows: list[dict[str, Any]] = []
        page_no = 1
        while True:
            page = self._fetch_page({**params, "page": str(page_no)})
            check_page_echo(SERVICE, "page", page_no, page.page_no, has_rows=bool(page.rows))
            rows.extend(page.rows)
            if limit is not None and len(rows) >= limit:
                return rows[:limit]
            if not page.rows or page.total_count is None or page_no * 100 >= page.total_count:
                return rows
            next_page = page_no + 1
            last_page = pages_for(page.total_count, 100)
            if limit is not None:
                last_page = min(last_page, pages_for(limit, 100))
            check_page_limit(SERVICE, next_page, last_page)
            page_no = next_page

    def text(self, detc_id: str | int) -> dict[str, Any]:
        """결정 하나를 한 행으로 돌려준다."""
        number = _number(detc_id)
        query = urllib.parse.urlencode(
            {"OC": self._api_key.secret, "target": "detc", "ID": number, "type": "JSON"}
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            if not any(KNOWN_FIELDS.intersection(item) for item in objects):
                raise ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)
            decision = next(
                (item for item in objects if set(DECISION_FIELDS).intersection(item)), None
            )
            if decision is None or not _same_number(decision.get("헌재결정례일련번호"), number):
                raise ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)
            row = _decision_row(decision)
        return mask_secret_in_rows([row], self._api_key.secret)[0]

    def _fetch_page(self, params: dict[str, str]) -> _Page:
        query = urllib.parse.urlencode({"OC": self._api_key.secret, **params})
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawSearch.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            if not any(KNOWN_FIELDS.intersection(item) for item in objects):
                raise ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)
            rows = [dict(item) for item in objects if LIST_FIELDS.intersection(item)]
            section = next((item for item in objects if "totalCnt" in item or "page" in item), {})
            total = _int_field(section, "totalCnt", status)
            page_no = _int_field(section, "page", status)
            rows = mask_secret_in_rows(rows, self._api_key.secret)
        return _Page(rows=rows, total_count=total, page_no=page_no)


def collect_detc(
    out_dir: Path,
    query: str | None = None,
    *,
    search_scope: int | None = None,
    decided_from: str | None = None,
    decided_to: str | None = None,
    max_rows: int | None = None,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """결정례 목록을 `law_detc.csv`로 저장한다."""
    client = DetcClient(oc, transport=transport, limiter=limiter)
    rows = client.search(
        query,
        search_scope=search_scope,
        decided_from=decided_from,
        decided_to=decided_to,
        max_rows=max_rows,
    )
    return write_rows_csv(rows, Path(out_dir) / "law_detc.csv")


def collect_detc_texts(
    out_dir: Path,
    ids: Iterable[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """결정 본문을 `detc_texts.csv`로 저장한다."""
    if isinstance(ids, (str, bytes)):
        raise ValueError("결정 번호 목록이어야 합니다.")
    items = list(ids)
    if not items:
        raise ValueError("결정 번호 목록이 비어 있습니다.")
    numbers = list(dict.fromkeys(_number(item) for item in items))
    client = DetcClient(oc, transport=transport, limiter=limiter)
    rows = [client.text(number) for number in numbers]
    return write_rows_csv(rows, Path(out_dir) / "detc_texts.csv")


def _number(value: object) -> str:
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if re.fullmatch(r"[0-9]+", token, re.ASCII) is None:
        raise ValueError("결정 번호가 올바르지 않습니다.")
    return token.lstrip("0") or "0"


def _same_number(value: object, expected: str) -> bool:
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if re.fullmatch(r"[0-9]+", token, re.ASCII) is None:
        return False
    return (token.lstrip("0") or "0") == (expected.lstrip("0") or "0")


def _date(value: str) -> str:
    token = value.strip() if isinstance(value, str) else ""
    try:
        if datetime.datetime.strptime(token, "%Y%m%d").strftime("%Y%m%d") == token:
            return token
    except ValueError:
        pass
    raise ValueError("결정일은 YYYYMMDD여야 합니다.")


def _dicts(value: object) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            objects.append(node)
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return objects


def _error_text(payload: dict[str, Any]) -> str | None:
    """최상위 또는 중첩 Response 객체에 담긴 오류 문구를 꺼낸다."""
    text = _envelope_text(payload)
    if text is not None:
        return text
    nested = payload.get("Response")
    return _envelope_text(nested) if isinstance(nested, dict) else None


def _payload(body: bytes, status: int) -> dict[str, Any]:
    payload = decode_json_object(body)
    if status != 200:
        message = None if payload is None else _error_text(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        raise ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)
    message = _error_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _decision_row(decision: dict[str, Any]) -> dict[str, Any]:
    def cell(value: object) -> object:
        return "" if value is None else value

    row = {name: clean_value(cell(decision.get(name))) for name in DECISION_FIELDS}
    row["재판부"] = TRIAL_NAMES.get(str(row["재판부구분코드"]), "")
    body = row["전문"]
    has_body = (
        bool(body.strip())
        if isinstance(body, str)
        else any(isinstance(item, str) and item.strip() for item in body)
        if isinstance(body, list)
        else False
    )
    row["본문상태"] = "있음" if has_body else "없음"
    for name, value in decision.items():
        if name not in row:
            row[name] = clean_value(cell(value))
    row["출처"] = "법제처 국가법령정보센터"
    return row
