"""자치법규 본문 수집 — 법제처 응답에서 글 부분만 순서대로 뽑는다."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect.client import (
    ApiError,
    RateLimiter,
    Transport,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    ACCESS_DENIED,
    BASE_URL,
    KEY_ENV_VAR,
    SERVICE,
    _envelope_text,
    _nested_envelope_text,
)

HTTP_OK = 200
INVALID_RESPONSE = "invalid-response"
_UNREADABLE_RESPONSE = "응답을 해석하지 못했습니다."

ORDINANCE_FIELDS = tuple(
    "자치법규ID 자치법규일련번호 공포일자 공포번호 자치법규명 시행일자 "  # noqa: SIM905
    "자치법규종류 지자체기관명 자치법규발의종류 담당부서명 제개정정보".split(" ")
)
KIND_NAMES = dict(
    zip(
        "C0001 C0002 C0003 C0004 C0006 C0010 C0011".split(" "),  # noqa: SIM905
        "조례 규칙 훈령 예규 기타 고시 의회규칙".split(" "),  # noqa: SIM905
        strict=True,
    )
)
ARTICLE_FIELDS = frozenset({"조문번호", "조문가지번호", "조문여부", "조제목", "조내용"})
ADDITIVE_FIELDS = frozenset({"부칙공포일자", "부칙공포번호", "부칙내용"})
APPENDIX_FIELDS = frozenset(
    {"별표번호", "별표가지번호", "별표구분", "별표제목", "별표첨부파일명", "별표내용"}
)
KNOWN_FIELDS = (
    frozenset(ORDINANCE_FIELDS)
    | ARTICLE_FIELDS
    | ADDITIVE_FIELDS
    | APPENDIX_FIELDS
    | {"전화번호", "개정문내용", "제개정이유내용"}
)
OMIT_FIELDS = {"전화번호", "개정문내용", "제개정이유내용"}
# 번호·제목·내용·구분 칸으로 옮겨 담는 이름. 그 밖의 필드는 받은 이름 그대로 남긴다.
PART_SOURCES = frozenset(
    [
        "조문번호",
        "조문가지번호",
        "조문여부",
        "조제목",
        "조내용",
        "부칙공포번호",
        "부칙내용",
        "별표번호",
        "별표가지번호",
        "별표제목",
        "별표내용",
    ]
)
SOURCE = "법제처 국가법령정보센터"
_PART_ORDER = {"부칙": 1, "별표": 2}
_NUMBER = re.compile(r"[0-9]+\Z", re.ASCII)


class OrdinTextClient:
    """자치법규 본문 API를 표준 라이브러리만으로 호출한다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC를 정하고 전송·간격 제한 도구를 준비한다."""
        self._oc = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def text(
        self, *, mst: str | int | None = None, id: str | int | None = None
    ) -> list[dict[str, Any]]:
        """자치법규 하나의 글을 조, 부칙, 별표의 차례로 돌려준다. 개정문과 이유는 넣지 않는다."""
        if (mst is None) == (id is None):
            raise ValueError("MST와 ID 중 하나만 주어야 합니다.")
        param, value = ("MST", mst) if mst is not None else ("ID", id)
        number = _number(value)
        query = urllib.parse.urlencode(
            {"OC": self._oc.secret, "target": "ordin", param: number, "type": "JSON"}
        )
        with masked_errors(self._oc.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            rows = _rows_from_body(body, status)
        return mask_secret_in_rows(rows, self._oc.secret)


def collect_ordin_texts(
    out_dir: Path,
    msts: Iterable[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """여러 자치법규의 글 부분을 `ordin_texts.csv`로 저장한다."""
    numbers = _numbers(msts)
    client = OrdinTextClient(oc, transport=transport, limiter=limiter)
    rows = [row for number in numbers for row in client.text(mst=number)]
    return write_rows_csv(rows, Path(out_dir) / "ordin_texts.csv")


def _number(value: object) -> str:
    """자치법규 번호는 ASCII 숫자여야 한다."""
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if _NUMBER.fullmatch(token) is None:
        raise ValueError("자치법규 번호가 올바르지 않습니다.")
    return token


def _numbers(values: Iterable[str | int]) -> list[str]:
    """목록을 먼저 모두 확인하고, 같은 번호는 한 번만 남긴다."""
    if isinstance(values, (str, bytes)):
        raise ValueError("자치법규 번호 목록이어야 합니다.")
    items = list(values)
    if not items:
        raise ValueError("자치법규 번호 목록이 비어 있습니다.")
    return list(dict.fromkeys(_number(item) for item in items))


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


def _dicts(value: object) -> Iterator[dict[str, Any]]:
    """JSON 객체를 깊이 우선 순서로 모두 찾는다."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _dicts(item)


def _rows_from_body(body: bytes, status: int) -> list[dict[str, Any]]:
    """응답에서 자치법규와 글 부분을 찾아 행으로 만든다."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = (
            _xml_envelope_text(body)
            if payload is None
            else _envelope_text(payload) or _nested_envelope_text(payload)
        )
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        message = _xml_envelope_text(body)
        if message is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    message = _envelope_text(payload) or _nested_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    objects = list(_dicts(payload))
    if not any(KNOWN_FIELDS.intersection(item) for item in objects):
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 자치법규 필드가 없습니다.", status=status)
    ordinance = next((item for item in objects if set(ORDINANCE_FIELDS).intersection(item)), {})
    base = _ordinance_row(ordinance)
    parts: list[dict[str, Any]] = []
    for item in objects:
        if ARTICLE_FIELDS.intersection(item):
            pieces = [(item, _article_row(item))]
        elif ADDITIVE_FIELDS.intersection(item):
            sources = _split_columns(item, ADDITIVE_FIELDS)
            pieces = [(source, _additive_row(source)) for source in sources]
        elif APPENDIX_FIELDS.intersection(item):
            part = {
                "구분": "별표",
                "번호": _cell(item.get("별표번호")),
                "가지번호": _cell(item.get("별표가지번호")),
                "제목": _text(item.get("별표제목")),
                "내용": _text(item.get("별표내용")),
            }
            pieces = [(item, part)]
        else:
            continue
        for source, part in pieces:
            for name, value in source.items():
                if name not in base and name not in part and name not in PART_SOURCES | OMIT_FIELDS:
                    part[name] = _cell(value)
            parts.append(part)
    # 부칙이 조보다 먼저 온다.
    parts.sort(key=lambda part: _PART_ORDER.get(part["구분"], 0))
    return [{**base, "순서": order, **part, "출처": SOURCE} for order, part in enumerate(parts, 1)]


def _ordinance_row(ordinance: dict[str, Any]) -> dict[str, Any]:
    """자치법규 필드를 채우고 안 나오는 필드는 빈칸으로 둔다."""
    row: dict[str, Any] = {}
    for name in ORDINANCE_FIELDS:
        row[name] = _cell(ordinance.get(name))
        if name == "자치법규종류":
            row["자치법규종류명"] = KIND_NAMES.get(str(row[name]), "")
    for name, value in ordinance.items():
        if name not in row and name not in OMIT_FIELDS:
            row[name] = _cell(value)
    return row


def _additive_row(item: dict[str, Any]) -> dict[str, Any]:
    """부칙 한 건을 한 행으로 만든다."""
    return {
        "구분": "부칙",
        "번호": _cell(item.get("부칙공포번호")),
        "가지번호": "",
        "제목": "",
        "내용": _text(item.get("부칙내용")),
    }


def _split_columns(item: dict[str, Any], fields: frozenset[str]) -> list[dict[str, Any]]:
    """부칙은 필드마다 나란한 목록으로 온다. 같은 자리의 값끼리 묶어 나눈다.

    목록이 아닌 필드가 있거나 길이가 다르면 짝을 알 수 없으므로 받은 그대로 둔다.
    """
    columns = [item[name] for name in fields if name in item]
    if len(columns) < 2 or not all(isinstance(column, list) for column in columns):
        return [item]
    size = len(columns[0])
    if size == 0 or any(len(column) != size for column in columns):
        return [item]
    return [
        {**item, **{name: item[name][at] for name in fields if name in item}} for at in range(size)
    ]


def _article_row(item: dict[str, Any]) -> dict[str, Any]:
    """조문 또는 조 제목을 한 행으로 만든다."""
    return {
        "구분": "제목" if item.get("조문여부") == "N" else "조",
        "번호": _article_number(item.get("조문번호")),
        "가지번호": _article_number(item.get("조문가지번호")),
        "제목": _text(item.get("조제목")),
        "내용": _text(item.get("조내용")),
    }


def _article_number(value: object) -> object:
    """조문번호를 읽는다. 같은 번호가 두 번 든 목록으로 오면 하나만 남긴다."""
    if isinstance(value, list) and value and all(item == value[0] for item in value):
        return _cell(value[0])
    return _cell(value)


def _cell(value: object) -> object:
    """없는 값만 빈 문자열로 바꾼다."""
    return "" if value is None else value


def _text(value: object) -> str:
    """문자열의 목록을 줄바꿈으로 이어 붙인다."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if all(isinstance(item, str) for item in value):
            return "\n".join(value)
        if all(
            isinstance(item, list) and all(isinstance(part, str) for part in item) for item in value
        ):
            return "\n".join(part for item in value for part in item)
    raise ApiError(SERVICE, INVALID_RESPONSE, "글 부분의 모양이 올바르지 않습니다.", status=HTTP_OK)
