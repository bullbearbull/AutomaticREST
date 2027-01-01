"""국가법령정보 법령용어 프리셋 — 법령용어의 뜻 수집.

받은 자료를 쓸 때는 출처를 표시한다. 요청을 보내는 IP나 도메인을 등록해야 한다.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_go_kr as law

SERVICE = law.SERVICE
BASE_URL = law.BASE_URL
KEY_ENV_VAR = law.KEY_ENV_VAR
SERVICE_PATH = "/lawService.do"
TARGET_VALUE = "lstrm"
CSV_NAME = "law_terms.csv"
_FIELD_TEXT = (
    "법령용어일련번호 법령용어명_한글 법령용어명_한자 법령용어코드 법령용어코드명 출처 법령용어정의"
)
FIELDS = tuple(_FIELD_TEXT.split())
#: 서비스의 `출처`는 우리 칸 `출처`와 겹쳐 `용어출처`로 담는다.
COLUMN_NAMES = {"출처": "용어출처"}
#: 열 모양 응답에서 목록 옆에 낱값으로 올 수 있는 응답 정보.
_RESPONSE_SCALARS = frozenset({"totalCnt", "page", "numOfRows", "target", "키워드"})
TERM_COLUMN = "검색어"
ORDER_COLUMN = "순서"
SOURCE_COLUMN = "출처"
SOURCE_VALUE = "법제처 국가법령정보센터"
_UNREADABLE_RESPONSE = "응답을 해석하지 못했습니다."


class TermClient:
    """국가법령정보 법령용어 조회 API를 표준 라이브러리만으로 호출한다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: c.Transport | None = None,
        limiter: c.RateLimiter | None = None,
    ) -> None:
        """OC를 정하고 전송·간격 제한 도구를 준비한다."""
        self._api_key = c.resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: c.Transport = c.urllib_transport if transport is None else transport
        self._limiter = c.RateLimiter() if limiter is None else limiter

    def term(self, name: str) -> list[dict[str, Any]]:
        """용어 하나의 뜻을 뜻마다 한 행으로 돌려준다.

        행은 `검색어`·`순서` 다음에 문서의 필드와 `용어출처`가 오고 끝에 `출처`가 붙는다.
        모르는 용어는 빈 목록이고, 정해진 필드가 없는 응답 가운데 빈 목록이나 0인 전체
        건수가 있으면 모르는 용어로 본다(짐작). 전체 건수가 받은 뜻보다 많으면 다음
        쪽까지 모으되 쪽 경계에서 겹친 뜻은 한 번만 담고, 그래도 모자라면 `ApiError`다.
        그 밖의 해석할 수 없는 응답도
        `ApiError`다. 용어가 비었거나 줄바꿈이 있으면 아무것도 보내지 않고
        `ValueError`다.
        """
        token = _check_term(name)
        with c.masked_errors(self._api_key.secret):
            meanings: list[dict[str, Any]] = []
            page_no = 1
            while True:
                query = {
                    law.KEY_PARAM: self._api_key.secret,
                    law.TARGET_PARAM: TARGET_VALUE,
                    law.QUERY_PARAM: token,
                    law.TYPE_PARAM: law.OUTPUT_TYPE,
                    law.DISPLAY_PARAM: str(law.DEFAULT_DISPLAY),
                    law.PAGE_PARAM: str(page_no),
                }
                url = f"{BASE_URL}{SERVICE_PATH}?{urllib.parse.urlencode(query)}"
                self._limiter.wait()
                status, body = self._transport(url, 30.0)
                page, total = _meanings_from_body(body, status)
                # 쪽 경계에서 같은 뜻이 다시 오면 한 번만 담는다.
                new_page = [item for item in page if item not in meanings] if meanings else page
                if page and not new_page:
                    message = "다음 쪽이 앞쪽과 같은 뜻만 담고 있습니다."
                    raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
                meanings.extend(new_page)
                if total is None or len(meanings) >= total:
                    break
                if not page:
                    message = "전체 건수보다 뜻이 적게 왔습니다."
                    raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
                page_no += 1
                c.check_page_limit(SERVICE, page_no)
            rows = [_row(token, i, m) for i, m in enumerate(meanings, start=1)]
        return c.mask_secret_in_rows(rows, self._api_key.secret)


def collect_law_terms(
    out_dir: Path,
    terms: str | Sequence[str],
    *,
    oc: str | None = None,
    transport: c.Transport | None = None,
    limiter: c.RateLimiter | None = None,
) -> Path:
    """여러 법령용어의 뜻을 모아 `law_terms.csv`로 저장하고 그 경로를 돌려준다.

    `terms`는 용어 하나나 그 목록이고, 겹친 용어는 한 번만 받는다. 빈 목록·빈 용어·
    줄바꿈이 든 용어·문자열이 아닌 값은 아무것도 보내지 않고 `ValueError`다.
    """
    names = _term_names(terms)
    client = TermClient(oc, transport=transport, limiter=limiter)
    rows = [row for name in names for row in client.term(name)]
    return c.write_rows_csv(rows, Path(out_dir) / CSV_NAME)


def _meanings_from_body(body: bytes, status: int) -> tuple[list[dict[str, Any]], int | None]:
    """응답 본문에서 뜻 목록과 전체 건수를 만든다. 오류 모양이면 `ApiError`."""
    payload = c.decode_json_object(body)
    envelope = (
        None if payload is None else law._envelope_text(payload) or _nested_envelope_text(payload)
    )
    if status != law.HTTP_OK:
        if payload is None:
            envelope = _xml_envelope_text(body)
        raise c.ApiError(SERVICE, str(status), envelope or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        if law._error_page(body):
            raise c.ApiError(SERVICE, law.ACCESS_DENIED, law._DENIED, status=status)
        envelope = _xml_envelope_text(body)
        if envelope is not None:
            raise c.ApiError(SERVICE, law.ACCESS_DENIED, envelope, status=status)
        raise c.ApiError(SERVICE, law.INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    if envelope is not None:
        raise c.ApiError(SERVICE, law.ACCESS_DENIED, envelope, status=status)
    return _meanings(payload, status)


def _nested_envelope_text(payload: dict[str, Any]) -> str | None:
    """`Response` 아래에 겹쳐 온 인증 실패 응답이면 그 글을 돌려준다."""
    nested = payload.get("Response")
    return law._envelope_text(nested) if isinstance(nested, dict) else None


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


def _meanings(payload: dict[str, Any], status: int) -> tuple[list[dict[str, Any]], int | None]:
    """응답에서 뜻 묶음을 모두 찾아 뜻마다의 사전 목록과 전체 건수로 돌려준다."""
    total = _total_count(payload)
    lists: list[list[Any]] = []
    dicts: list[dict[str, Any]] = []
    _find_groups(payload, lists, dicts)
    # 목록 묶음이 있으면 바깥 객체의 낱개 필드는 요약으로 보고 목록만 뜻으로 본다(짐작).
    groups: list[Any] = lists if lists else dicts
    if not groups:
        if total in (None, 0) and _has_empty_marker(payload):
            return [], total
        message = "응답에 정해진 필드가 없습니다."
        raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
    meanings: list[dict[str, Any]] = []
    for group in groups:
        meanings.extend(_expand_group(group, status))
    return meanings, total


def _expand_group(node: Any, status: int) -> list[dict[str, Any]]:
    """뜻 묶음 하나(목록·객체·열 모양)를 뜻마다의 사전 목록으로 편다."""
    if isinstance(node, list):
        if not all(isinstance(item, dict) for item in node):
            message = "목록에 객체가 아닌 값이 있습니다."
            raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
        return [{str(key): value for key, value in item.items()} for item in node]
    if not any(isinstance(node.get(name), list) for name in FIELDS):
        return [{str(key): value for key, value in node.items()}]
    columns: dict[str, list[Any]] = {
        str(key): value for key, value in node.items() if isinstance(value, list)
    }
    scalars = {str(key): value for key, value in node.items() if not isinstance(value, list)}
    # 전체 건수 같은 응답 정보만 모든 행에 붙인다. 뜻마다 다를 수 있는 값(용례 등)이 하나만
    # 오면 어느 행의 것인지 알 수 없으므로 섞인 모양으로 본다.
    if any(name not in _RESPONSE_SCALARS for name in scalars):
        message = "응답의 필드 모양이 섞여 있습니다."
        raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
    lengths = {len(column) for column in columns.values()}
    if len(lengths) > 1:
        message = "응답의 필드 길이가 서로 다릅니다."
        raise c.ApiError(SERVICE, law.INVALID_RESPONSE, message, status=status)
    count = next(iter(lengths), 0)
    return [
        {**scalars, **{name: column[i] for name, column in columns.items()}} for i in range(count)
    ]


def _find_groups(node: Any, lists: list[list[Any]], dicts: list[dict[str, Any]]) -> None:
    """정해진 필드를 가진 목록·객체 묶음을 바깥 키 이름과 상관없이 모두 찾는다."""
    if isinstance(node, list):
        if any(isinstance(i, dict) and any(n in i for n in FIELDS) for i in node):
            lists.append(node)
            return
        children: list[Any] = node
    elif isinstance(node, dict):
        if any(name in node for name in FIELDS):
            dicts.append(node)
            return
        children = list(node.values())
    else:
        return
    for child in children:
        _find_groups(child, lists, dicts)


def _total_count(node: Any) -> int | None:
    """응답 어딘가의 전체 건수를 읽는다. 없거나 숫자가 아니면 `None`이다."""
    if isinstance(node, dict):
        total = c.read_int(node.get(law.TOTAL_COUNT))
        if total is not None:
            return total
        children: list[Any] = list(node.values())
    elif isinstance(node, list):
        children = node
    else:
        return None
    return next((t for child in children if (t := _total_count(child)) is not None), None)


def _has_empty_marker(node: Any) -> bool:
    """값이 없는 응답인지 본다 — 빈 목록이나 0인 전체 건수를 그 표시로 본다(짐작)."""
    if isinstance(node, list):
        return not node or any(_has_empty_marker(item) for item in node)
    if isinstance(node, dict):
        return c.read_int(node.get(law.TOTAL_COUNT)) == 0 or any(
            _has_empty_marker(value) for value in node.values()
        )
    return False


def _row(term: str, order: int, meaning: dict[str, Any]) -> dict[str, Any]:
    """뜻 하나를 CSV 한 행으로 만든다(없거나 null인 필드는 빈 문자열)."""
    row: dict[str, Any] = {TERM_COLUMN: term, ORDER_COLUMN: order}
    for name in FIELDS:
        value = meaning.get(name)
        row[COLUMN_NAMES.get(name, name)] = "" if value is None else value
    for name, value in meaning.items():
        if name not in FIELDS and name not in row:
            row[name] = "" if value is None else value
    row[SOURCE_COLUMN] = SOURCE_VALUE
    return row


def _check_term(name: str) -> str:
    """용어 하나를 확인하고 앞뒤 공백을 다듬어 돌려준다."""
    if not isinstance(name, str):
        raise ValueError("용어는 문자열이어야 합니다.")
    token = name.strip()
    if not token or "\n" in name or "\r" in name:
        raise ValueError("용어가 비어 있거나 줄바꿈이 있습니다.")
    return token


def _term_names(terms: str | Sequence[str]) -> list[str]:
    """용어 하나나 목록을 확인해 겹친 것을 빼고 처음 나온 순서로 돌려준다."""
    if isinstance(terms, str):
        items: Sequence[Any] = [terms]
    elif isinstance(terms, Sequence) and not isinstance(terms, (bytes, bytearray)):
        items = terms
    else:
        raise ValueError("용어는 문자열이나 문자열 목록이어야 합니다.")
    names = list(dict.fromkeys(_check_term(item) for item in items))
    if not names:
        raise ValueError("용어가 비어 있습니다.")
    return names
