"""국가법령정보 프리셋 — 법령 신구법 비교 본문 수집."""

from __future__ import annotations

import urllib.parse
from collections import deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect.client import (
    ApiError,
    RateLimiter,
    Transport,
    ascii_int,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    SERVICE,
    LawClient,
    _envelope_text,
)

TARGET = "oldAndNew"
ID_PARAM = "MST"
OUTPUT_TYPE = "JSON"
SOURCE = "법제처 국가법령정보센터"
_DENIED = "인증에 실패했습니다."

_INFO_FIELDS = (
    "법령일련번호",
    "법령ID",
    "시행일자",
    "공포일자",
    "공포번호",
    "현행여부",
    "제개정구분명",
    "법령명",
    "법종구분",
)
_COMPARE_KEYS = frozenset(
    {
        "신구법존재여부",
        "구조문_기본정보",
        "신조문_기본정보",
        "구조문목록",
        "신조문목록",
    }
)
_MISSING = object()


@dataclass(frozen=True)
class _Article:
    no: str
    text: str


class CompareClient(LawClient):
    """법령 하나의 신구법 비교를 조문 쌍으로 읽는다."""

    def changes(self, mst: int | str) -> list[dict[str, Any]]:
        """신구법 비교 결과를 조문 쌍 행으로 모은다."""
        number = _check_mst(mst)
        query = urllib.parse.urlencode(
            {"OC": self._api_key.secret, "target": TARGET, ID_PARAM: number, "type": OUTPUT_TYPE}
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            compare = _find_compare(payload)
            if compare is None:
                raise _invalid(status)
            rows = _rows_for_compare(compare, status)
        return mask_secret_in_rows(rows, self._api_key.secret)


def collect_law_changes(
    out_dir: Path,
    msts: Iterable[int | str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """여러 법령의 신구법 비교 행을 `law_changes.csv`로 저장한다."""
    if isinstance(msts, (str, bytes)):
        raise ValueError("법령 일련번호 목록이어야 합니다.")
    numbers = list(dict.fromkeys(_check_mst(value) for value in msts))
    if not numbers:
        raise ValueError("법령 일련번호 목록이 비어 있습니다.")
    client = CompareClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    for number in numbers:
        rows.extend(client.changes(number))
    return write_rows_csv(rows, Path(out_dir) / "law_changes.csv")


def _check_mst(value: object) -> str:
    """법령 일련번호를 1 이상의 ASCII 숫자 문자열로 검증한다."""
    if isinstance(value, bool):
        raise ValueError("법령 일련번호는 1 이상의 정수여야 합니다.")
    if isinstance(value, int):
        if value >= 1:
            return str(value)
    elif isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None and number >= 1:
            return str(number)
    raise ValueError("법령 일련번호는 1 이상의 정수여야 합니다.")


def _payload(body: bytes, status: int) -> dict[str, Any]:
    """응답을 JSON 객체로 읽고 인증·형식 오류를 `ApiError`로 바꾼다."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        if payload is None:
            message = _xml_envelope_text(body)
        else:
            message = _envelope_text(payload) or _nested_envelope_text(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        message = _xml_envelope_text(body)
        if message is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
        if _error_page(body):
            raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
        raise _invalid(status)
    message = _envelope_text(payload)
    if message is None:
        message = _nested_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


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


def _nested_envelope_text(payload: Mapping[str, Any]) -> str | None:
    """`Response` 아래에 겹쳐 온 인증 실패 응답이면 그 글을 돌려준다."""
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


def _invalid(status: int = HTTP_OK) -> ApiError:
    return ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)


def _iter_objects(root: object) -> Iterator[Mapping[str, Any]]:
    """객체를 문서 순서대로 깊이 우선 탐색한다."""
    pending: list[object] = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def _find_compare(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """신구법 비교 객체를 필드 이름으로 찾는다."""
    fallback: Mapping[str, Any] | None = None
    for node in _iter_objects(payload):
        if "신구법존재여부" in node:
            return node
        matched = sum(key in node for key in _COMPARE_KEYS)
        if matched >= 2:
            return node
        if matched and fallback is None:
            fallback = node
    return fallback


def _find_value(root: Mapping[str, Any], key: str) -> object:
    """root 아래에서 첫 번째 값을 찾는다."""
    for node in _iter_objects(root):
        if key in node:
            return node[key]
    return _MISSING


def _cell(value: object) -> object:
    return "" if value is None or value is _MISSING else value


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows_for_compare(compare: Mapping[str, Any], status: int) -> list[dict[str, Any]]:
    """비교 객체를 조문 쌍 행으로 바꾼다."""
    if str(compare.get("신구법존재여부", "")).strip().upper() == "N":
        return []
    old_info = _mapping(_find_value(compare, "구조문_기본정보"))
    new_info = _mapping(_find_value(compare, "신조문_기본정보"))
    old_articles = _articles(_find_value(compare, "구조문목록"), status)
    new_articles = _articles(_find_value(compare, "신조문목록"), status)
    base = _base_row(compare, old_info, new_info)
    rows: list[dict[str, Any]] = []
    for sequence, (old, new) in enumerate(_pair_articles(old_articles, new_articles), 1):
        row = dict(base)
        row["순서"] = sequence
        row["구조문"] = old.text if old is not None else ""
        row["신조문"] = new.text if new is not None else ""
        row["출처"] = SOURCE
        rows.append(row)
    return rows


def _base_row(
    compare: Mapping[str, Any],
    old_info: Mapping[str, Any],
    new_info: Mapping[str, Any],
) -> dict[str, Any]:
    """비교 행의 공통 칸을 만들고 이름 없는 필드를 보존한다."""
    row: dict[str, Any] = {
        "법령ID": _cell(new_info.get("법령ID")),
        "법령명": _cell(new_info.get("법령명")),
        "구_법령일련번호": _cell(old_info.get("법령일련번호")),
        "구_공포일자": _cell(old_info.get("공포일자")),
        "구_시행일자": _cell(old_info.get("시행일자")),
        "신_법령일련번호": _cell(new_info.get("법령일련번호")),
        "신_공포일자": _cell(new_info.get("공포일자")),
        "신_시행일자": _cell(new_info.get("시행일자")),
        "제개정구분명": _cell(new_info.get("제개정구분명")),
    }
    for name, value in old_info.items():
        if name not in _INFO_FIELDS:
            row[f"구_{name}"] = _cell(value)
    for name, value in new_info.items():
        if name not in _INFO_FIELDS:
            row[f"신_{name}"] = _cell(value)
    for name, value in compare.items():
        if name not in _COMPARE_KEYS and name not in row:
            row[name] = _cell(value)
    return row


def _article_values(container: object) -> list[object]:
    """조문 목록 껍질에서 조문 값만 문서 순서대로 꺼낸다."""
    if container is _MISSING or container is None:
        return []
    if isinstance(container, Mapping):
        if "조문" in container:
            return [container["조문"]]
        if "content" in container or "no" in container:
            return [container]
        return [node["조문"] for node in _iter_objects(container) if "조문" in node]
    if isinstance(container, list):
        values: list[object] = []
        for item in container:
            values.extend(_article_values(item))
        return values
    return [container]


def _articles(container: object, status: int) -> list[_Article]:
    """조문 값을 문자열 또는 content/no 객체로 정규화한다."""
    articles: list[_Article] = []
    for value in _article_values(container):
        # 빈 글자·빈 객체는 조문이 아니라 빈 자리다.
        if value is None or value == "" or value == {}:
            continue
        if isinstance(value, list):
            articles.extend(_articles(value, status))
        elif isinstance(value, str):
            articles.append(_Article("", value))
        elif isinstance(value, Mapping):
            text = value.get("content")
            if text is None:
                text = ""
            if not isinstance(text, str):
                raise _invalid(status)
            articles.append(_Article(str(_cell(value.get("no"))), text))
        else:
            raise _invalid(status)
    return articles


def _number_key(value: str) -> str:
    token = value.strip()
    number = ascii_int(token)
    return str(number) if number is not None else token


def _pair_articles(
    old: Sequence[_Article], new: Sequence[_Article]
) -> list[tuple[_Article | None, _Article | None]]:
    """양쪽 모두 번호가 있으면 번호로, 아니면 위치로 짝짓는다."""
    if old and new and all(item.no for item in old) and all(item.no for item in new):
        by_number: dict[str, deque[int]] = {}
        for index, item in enumerate(new):
            by_number.setdefault(_number_key(item.no), deque()).append(index)
        used: set[int] = set()
        pairs: list[tuple[_Article | None, _Article | None]] = []
        for item in old:
            candidates = by_number.get(_number_key(item.no))
            matched_index = candidates.popleft() if candidates else None
            if matched_index is not None:
                used.add(matched_index)
            pairs.append((item, new[matched_index] if matched_index is not None else None))
        pairs.extend((None, item) for index, item in enumerate(new) if index not in used)
        return pairs
    return list(zip_longest(old, new))
