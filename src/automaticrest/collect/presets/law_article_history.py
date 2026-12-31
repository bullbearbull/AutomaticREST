"""국가법령정보 프리셋 — 조문 변경 이력과 기간별 변경 조문 수집."""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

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
    SERVICE,
    _envelope_text,
    _nested_envelope_text,
    _xml_envelope_text,
)

TARGET = "lsJoHstInf"
OUTPUT_TYPE = "JSON"
DISPLAY = 100
SOURCE = "법제처 국가법령정보센터"
_DENIED = "인증에 실패했습니다."

LAW_FIELDS = (
    "법령ID",
    "법령명한글",
    "법령일련번호",
    "공포일자",
    "공포번호",
    "제개정구분명",
    "소관부처명",
    "소관부처코드",
    "법령구분명",
    "시행일자",
)
ARTICLE_FIELDS = (
    "조문정보",
    "조문번호",
    "변경사유",
    "조문링크",
    "조문변경일",
    "조문변경이력상세링크",
    "조문개정일",
    "조문시행일",
)
_NAMED_FIELDS = frozenset(LAW_FIELDS + ARTICLE_FIELDS)
_ARTICLE_MARKERS = frozenset(ARTICLE_FIELDS) - {"조문정보"}
_DATE = re.compile(r"[0-9]{8}", re.ASCII)
_ARTICLE = re.compile(r"제?\s*([0-9]+)\s*조(?:\s*의\s*([0-9]+))?", re.ASCII)
_PLAIN_ARTICLE = re.compile(r"[0-9]+", re.ASCII)


class ArticleHistoryClient:
    """조문 변경 이력을 조회한다. 하루 자료는 다음 날부터 이용할 수 있다."""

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
        return f"ArticleHistoryClient(oc={MASK})"

    def article(
        self, law_id: int | str, article: int | str, branch: int = 0
    ) -> list[dict[str, Any]]:
        """한 조문의 변경 이력을 모은다. 하루 자료는 다음 날부터 이용할 수 있다."""
        identifier = _law_id(law_id)
        jo = _article_code(article, branch)
        base = {
            "target": TARGET,
            "ID": identifier,
            "JO": jo,
            "display": str(DISPLAY),
            "type": OUTPUT_TYPE,
        }
        rows: list[dict[str, Any]] = []
        previous_signature: str | None = None
        page_no = 1
        while True:
            payload = self._request("/lawService.do", {**base, "page": str(page_no)})
            total, echoed = _page_info(payload)
            records = _extract_article_records(payload)
            if total == 0:
                return mask_secret_in_rows(rows, self._api_key.secret)
            if not records:
                if page_no == 1 and not _has_named_fields(payload):
                    raise _invalid()
                if total is None:
                    break
                if not _has_named_fields(payload):
                    raise _invalid()
                check_page_echo(SERVICE, "page", page_no, echoed, has_rows=True)
                if page_no * DISPLAY >= total:
                    break
                next_page = page_no + 1
                check_page_limit(SERVICE, next_page, pages_for(total, DISPLAY))
                page_no = next_page
                continue
            signature = _signature(records)
            if page_no > 1 and total is None and signature == previous_signature:
                break
            check_page_echo(SERVICE, "page", page_no, echoed, has_rows=True)
            rows.extend(_normalize(record) for record in records)
            if total is not None and page_no * DISPLAY >= total:
                break
            next_page = page_no + 1
            last_page = None if total is None else pages_for(total, DISPLAY)
            check_page_limit(SERVICE, next_page, last_page)
            previous_signature = signature
            page_no = next_page
        return mask_secret_in_rows(rows, self._api_key.secret)

    def changed(self, day_from: str, day_to: str) -> list[dict[str, Any]]:
        """기간에 변경된 모든 조문을 모은다. 하루 자료는 다음 날부터 이용할 수 있다."""
        start = _date(day_from)
        end = _date(day_to)
        if start > end:
            raise ValueError("시작일은 종료일보다 늦을 수 없습니다.")
        base = {
            "target": TARGET,
            "fromRegDt": start,
            "toRegDt": end,
            "display": str(DISPLAY),
            "type": OUTPUT_TYPE,
        }
        rows: list[dict[str, Any]] = []
        seen_laws: set[str] = set()
        page_no = 1
        while True:
            payload = self._request("/lawSearch.do", {**base, "page": str(page_no)})
            total, echoed = _page_info(payload)
            laws = _find_law_nodes(payload)
            if total == 0:
                return mask_secret_in_rows(rows, self._api_key.secret)
            if total is not None and total > 0 and not laws:
                raise _invalid()
            if not laws:
                if page_no == 1 and not _has_named_fields(payload):
                    raise _invalid()
                break
            check_page_echo(SERVICE, "page", page_no, echoed, has_rows=True)
            added = 0
            for law in laws:
                signature = _signature([law])
                if signature in seen_laws:
                    continue
                seen_laws.add(signature)
                added += 1
                records = _extract_article_records(law)
                if records:
                    rows.extend(_normalize(record) for record in records)
                else:
                    rows.append(_normalize(_merge_record([law])))
            if total is not None and len(seen_laws) >= total:
                break
            if not added:
                break
            check_page_limit(SERVICE, page_no + 1)
            page_no += 1
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _request(self, path: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        """한 쪽을 요청하고 JSON 객체로 돌려준다."""
        with masked_errors(self._api_key.secret):
            query = {KEY_PARAM: self._api_key.secret, **params}
            url = f"{BASE_URL}{path}?{urllib.parse.urlencode(query)}"
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            return _payload(body, status)


def collect_article_history(
    out_dir: Path,
    articles: Iterable[tuple[int | str, int | str]],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """조문 이력을 `article_history.csv`로 저장한다."""
    if isinstance(articles, (str, bytes)):
        raise ValueError("(법령 ID, 조문) 목록이어야 합니다.")
    requests: list[tuple[int | str, int | str]] = []
    seen: set[tuple[int, str]] = set()
    for pair in articles:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError("(법령 ID, 조문) 쌍이어야 합니다.")
        law_id, article = pair
        identifier = _law_id(law_id)
        jo = _article_code(article, 0)
        # "001971"과 1971은 같은 법령이므로 한 번만 요청한다. 요청하는 글자는 받은 그대로다.
        key = (int(identifier), jo)
        if key not in seen:
            seen.add(key)
            requests.append((law_id, article))
    if not requests:
        raise ValueError("조문 목록이 비어 있습니다.")
    client = ArticleHistoryClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    for law_id, article in requests:
        rows.extend(client.article(law_id, article))
    return write_rows_csv(rows, Path(out_dir) / "article_history.csv")


def collect_articles_changed(
    out_dir: Path,
    day_from: str,
    day_to: str,
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """기간별 변경 조문을 `articles_changed.csv`로 저장한다."""
    start = _date(day_from)
    end = _date(day_to)
    if start > end:
        raise ValueError("시작일은 종료일보다 늦을 수 없습니다.")
    client = ArticleHistoryClient(oc, transport=transport, limiter=limiter)
    rows = client.changed(start, end)
    return write_rows_csv(rows, Path(out_dir) / "articles_changed.csv")


def _law_id(value: object) -> str:
    if isinstance(value, bool):
        raise ValueError("법령 ID는 1 이상의 정수여야 합니다.")
    if isinstance(value, int):
        if value >= 1:
            return str(value)
    elif isinstance(value, str):
        token = value.strip()
        number = ascii_int(token)
        if number is not None and number >= 1:
            return token
    raise ValueError("법령 ID는 1 이상의 정수여야 합니다.")


def _article_code(value: object, branch: int) -> str:
    if isinstance(branch, bool) or not isinstance(branch, int) or not 0 <= branch <= 99:
        raise ValueError("가지는 0~99의 정수여야 합니다.")
    number: int
    subnumber: int
    if isinstance(value, bool):
        raise ValueError("조문이 올바르지 않습니다.")
    if isinstance(value, int):
        number, subnumber = value, branch
    elif isinstance(value, str):
        token = value.strip()
        if len(token) == 6 and token.isascii() and token.isdigit():
            number, subnumber = int(token[:4]), int(token[4:])
            if branch and branch != subnumber:
                raise ValueError("조문의 가지가 일치하지 않습니다.")
        else:
            match = _ARTICLE.fullmatch(token)
            if match is None:
                match = _PLAIN_ARTICLE.fullmatch(token)
                if match is None:
                    raise ValueError("조문이 올바르지 않습니다.")
                number, subnumber = int(match.group()), branch
            else:
                number = int(match.group(1))
                text_branch = int(match.group(2)) if match.group(2) is not None else branch
                if branch and match.group(2) is not None and text_branch != branch:
                    raise ValueError("조문의 가지가 일치하지 않습니다.")
                subnumber = text_branch
    else:
        raise ValueError("조문이 올바르지 않습니다.")
    if not 1 <= number <= 9999 or not 0 <= subnumber <= 99:
        raise ValueError("조문이 올바르지 않습니다.")
    return f"{number:04d}{subnumber:02d}"


def _date(value: object) -> str:
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다.")
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError as exc:
        raise ValueError("날짜가 실제로 존재하지 않습니다.") from exc
    return value


def _payload(body: bytes, status: int) -> Mapping[str, Any]:
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = (
            _xml_envelope_text(body)
            if payload is None
            else _envelope_text(payload) or _nested_envelope_text(payload)
        )
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    message = _denied_message(body, payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    if payload is None:
        raise _invalid()
    return payload


def _denied_message(body: bytes, payload: Mapping[str, Any] | None) -> str | None:
    """HTTP 200으로 온 인증 오류 응답이면 안내 글을 돌려준다."""
    if payload is not None:
        for candidate in (payload, payload.get("Response")):
            if isinstance(candidate, Mapping):
                message = _envelope_text(candidate)
                if message is not None:
                    return message
        return None
    message = _xml_envelope_text(body)
    if message is not None:
        return message
    return _DENIED if _error_page(body) else None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "<body", "error500")
    )


def _invalid() -> ApiError:
    return ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=HTTP_OK)


def _iter_objects(root: object) -> Iterator[Mapping[str, Any]]:
    pending: list[object] = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def _page_info(payload: Mapping[str, Any]) -> tuple[int | None, int | None]:
    section = next(
        (node for node in _iter_objects(payload) if "totalCnt" in node or "page" in node), {}
    )
    return _int_field(section, "totalCnt"), _int_field(section, "page")


def _int_field(section: Mapping[str, Any], name: str) -> int | None:
    if name not in section:
        return None
    value = section[name]
    if isinstance(value, bool):
        raise _invalid()
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None:
            return number
    raise _invalid()


def _has_named_fields(payload: object) -> bool:
    return any(_NAMED_FIELDS.intersection(node) for node in _iter_objects(payload))


def _has_article(node: Mapping[str, Any]) -> bool:
    if _ARTICLE_MARKERS.intersection(node):
        return True
    if "조문정보" not in node:
        return False
    value = node["조문정보"]
    if isinstance(value, (Mapping, list)) or value is None:
        return False
    return value.strip() != "" if isinstance(value, str) else True


def _extract_article_records(root: object) -> list[dict[str, Any]]:
    """조문 객체를 찾아 조상의 법령 필드와 합친다."""
    records: list[dict[str, Any]] = []

    def walk(node: object, chain: list[Mapping[str, Any]]) -> None:
        if isinstance(node, Mapping):
            current = [*chain, node]
            if _has_article(node):
                records.append(_merge_record(current))
                return
            for value in node.values():
                walk(value, current)
        elif isinstance(node, list):
            for item in node:
                walk(item, chain)

    walk(root, [])
    return records


def _find_law_nodes(root: object) -> list[Mapping[str, Any]]:
    """바깥쪽 법령 객체를 문서 순서대로 찾는다."""
    laws: list[Mapping[str, Any]] = []

    def holds_law(node: Mapping[str, Any]) -> bool:
        if set(LAW_FIELDS).intersection(node):
            return True
        info = node.get("법령정보")
        return isinstance(info, Mapping) and bool(set(LAW_FIELDS).intersection(info))

    def walk(node: object) -> None:
        if isinstance(node, Mapping):
            if holds_law(node):
                laws.append(node)
                return
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(root)
    return laws


def _merge_record(chain: list[Mapping[str, Any]]) -> dict[str, Any]:
    """이름 있는 조상·조문 객체의 필드를 안쪽 값이 우선하도록 합친다."""
    record: dict[str, Any] = {}
    for node in chain:
        info = node.get("법령정보")
        if isinstance(info, Mapping):
            for name, value in info.items():
                record[name] = value
        if not _NAMED_FIELDS.intersection(node):
            continue
        for name, value in node.items():
            if name == "법령정보":
                continue
            if name == "조문정보" and isinstance(value, (Mapping, list)):
                continue
            record[name] = value
    return record


def _normalize(record: Mapping[str, Any]) -> dict[str, Any]:
    """정해진 칸 순서를 만들고 누락·null을 빈 문자열로 바꾼다."""
    row: dict[str, Any] = {}
    for name in LAW_FIELDS + ARTICLE_FIELDS:
        row[name] = _cell(record.get(name))
    for name, value in record.items():
        if name not in row:
            row[name] = _cell(value)
    number = record.get("조문번호")
    token = number.strip() if isinstance(number, str) else ""
    if len(token) == 6 and token.isascii() and token.isdigit():
        article_no = int(token[:4])
        row["조"] = article_no if article_no > 0 else ""
        row["가지"] = int(token[4:]) if article_no > 0 else ""
    else:
        row["조"] = ""
        row["가지"] = ""
    row["출처"] = SOURCE
    return row


def _cell(value: object) -> object:
    return "" if value is None else value


def _signature(records: Sequence[Mapping[str, Any]]) -> str:
    return json.dumps(records, ensure_ascii=False, sort_keys=True, default=str)
