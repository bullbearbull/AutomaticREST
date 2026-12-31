"""국가법령정보 프리셋 — 행정규칙 한 개의 본문(조문·부칙·별표·첨부파일) 조회 수집.

받은 자료를 쓸 때는 출처를 표시한다. 목록 검색은 law_go_kr.py가 맡는다.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    ascii_int,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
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
    SERVICE,
    _envelope_text,
    _positive,
)

DETAIL_PATH = "/lawService.do"
#: 본문 조회 대상(문서의 `target` 값).
TARGET = "admrul"
#: 모든 요청에 붙이는 출력 형태(문서: type=JSON).
OUTPUT_TYPE = "JSON"
#: 행정규칙 일련번호를 싣는 요청 변수.
ID_PARAM = "ID"
#: 모든 행에 붙이는 출처 — 이용 약관이 요구하는 표시.
SOURCE = "법제처 국가법령정보센터"
#: 응답에서 행정규칙 객체를 찾을 기준 필드.
RULE_ID_FIELD = "행정규칙일련번호"
#: 가이드가 이름 지은 행정규칙 필드. 사람에 관한 두 필드는 행에서 뺀다.
RULE_FIELDS = (
    "행정규칙일련번호",
    "행정규칙명",
    "행정규칙종류",
    "행정규칙종류코드",
    "발령일자",
    "발령번호",
    "제개정구분명",
    "제개정구분코드",
    "조문형식여부",
    "행정규칙ID",
    "소관부처명",
    "소관부처코드",
    "상위부처명",
    "담당부서기관코드",
    "담당부서기관명",
    "현행여부",
    "시행일자",
    "생성일자",
)
#: 가이드가 이름 지었지만 칸을 따로 두지 않은 본문 하위 필드.
EXTRA_PART_FIELDS = ("부칙공포일자", "별표구분", "별표서식PDF파일링크")
#: 가이드가 이름 지은 모든 필드. 이름 붙은 필드는 부분 행으로만 실는다.
NAMED_FIELDS = frozenset(
    {
        *RULE_FIELDS,
        "담당자명",
        "전화번호",
        "조문내용",
        "부칙",
        "부칙공포일자",
        "부칙공포번호",
        "부칙내용",
        "별표",
        "별표번호",
        "별표가지번호",
        "별표구분",
        "별표제목",
        "별표서식파일링크",
        "별표서식PDF파일링크",
        "별표내용",
        "첨부파일",
        "첨부파일명",
        "첨부파일링크",
    }
)
#: 본문이 없을 때 구분 칸에 쓰는 표시.
NO_BODY = "본문 없음"

#: 값이 빠졌음을 널과 구별해 두는 표시.
_MISSING = object()


class AdmrulTextClient:
    """국가법령정보 공동활용 행정규칙 본문 조회 API를 표준 라이브러리만으로 호출한다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 목록 검색과 같은 `AUTOMATICREST_LAW_OC` 환경
    변수를 읽는다. `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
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
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 끝자리도 보이지 않게 모두 가린다."""
        return f"AdmrulTextClient(oc={MASK})"

    def text(self, rule_id: int | str) -> list[dict[str, Any]]:
        """행정규칙 한 개의 본문을 부분별 행으로 읽어 온다.

        행은 조문(항목마다 하나)·부칙·별표·첨부파일 순서이고, 부분이 하나도 없으면
        구분이 "본문 없음"인 한 행을 돌려준다. 개정문과 제개정이유는 넣지 않는다.
        """
        number = _check_rule_id(rule_id)
        with masked_errors(self._api_key.secret):
            url = self._url(number)
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            rows = _rows_from_body(body, status)
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _url(self, number: int) -> str:
        """OC를 붙인 본문 조회 주소를 만든다."""
        query = {
            "OC": self._api_key.secret,
            "target": TARGET,
            ID_PARAM: str(number),
            "type": OUTPUT_TYPE,
        }
        return f"{BASE_URL}{DETAIL_PATH}?{urllib.parse.urlencode(query)}"


def collect_admrul_texts(
    out_dir: Path,
    rule_ids: Sequence[object],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """행정규칙 본문 행을 모아 `admrul_texts.csv`로 저장하고 그 경로를 돌려준다.

    같은 번호는 한 번만 읽는다. 목록이 비었거나 번호 가운데 틀린 것이 있으면 아무
    요청도 보내기 전에 멈춘다.
    """
    numbers = _check_rule_ids(rule_ids)
    client = AdmrulTextClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    for number in numbers:
        rows.extend(client.text(number))
    return write_rows_csv(rows, Path(out_dir) / "admrul_texts.csv")


def _rows_from_body(body: bytes, status: int) -> list[dict[str, Any]]:
    """응답 본문을 부분별 행으로 푼다. 오류 모양이거나 해석할 수 없으면 `ApiError`."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = (
            _xml_envelope_text(body)
            if payload is None
            else _envelope_text(payload) or _nested_envelope_text(payload)
        )
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        envelope = _xml_envelope_text(body)
        if envelope is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    envelope = _envelope_text(payload)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    rule = _find_rule(payload)
    if rule is None:
        nested = _nested_envelope_text(payload)
        if nested is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, nested, status=status)
        message = "응답에서 행정규칙 정보를 찾지 못했습니다."
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)
    return _rows_for_rule(rule, payload, status)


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
    """겉이름 아래에 든 인증 실패 응답(`result`·`msg`)을 찾는다."""
    for node in _iter_objects(payload):
        envelope = _envelope_text(node)
        if envelope is not None:
            return envelope
    return None


def _iter_objects(root: object) -> Iterator[Mapping[str, Any]]:
    """받은 값 안의 객체를 문서 순서대로 훑는다."""
    stack: list[object] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            yield node
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))


def _find_rule(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """응답 전체에서 행정규칙일련번호를 가진 첫 객체를 찾는다."""
    for node in _iter_objects(payload):
        if RULE_ID_FIELD in node:
            return node
    return None


def _find_value(root: Mapping[str, Any], key: str) -> object:
    """root 안에서 같은 이름의 첫 값을 찾는다. 없으면 `_MISSING`을 돌려준다."""
    for node in _iter_objects(root):
        if key in node:
            return node[key]
    return _MISSING


def _rows_for_rule(
    rule: Mapping[str, Any], payload: Mapping[str, Any], status: int
) -> list[dict[str, Any]]:
    """행정규칙 객체를 부분별 행으로 바꾼다. 부분이 하나도 없으면 본문 없음 한 행."""
    base = _base_fields(rule)
    rows: list[dict[str, Any]] = []
    sequence = 0
    for text in _article_texts(payload, status):
        sequence += 1
        rows.append(_part_row(base, sequence, "조문", {"내용": text}))
    for source in _part_sources(
        payload, "부칙", ("부칙공포일자", "부칙공포번호", "부칙내용"), status
    ):
        sequence += 1
        rows.append(
            _part_row(
                base,
                sequence,
                "부칙",
                {
                    "번호": _field_value(_find_value(source, "부칙공포번호")),
                    "내용": _joined_text(_find_value(source, "부칙내용"), status, "부칙내용"),
                    "부칙공포일자": _field_value(_find_value(source, "부칙공포일자")),
                },
            )
        )
        _keep_others(rows[-1], source, rule)
    for source in _part_sources(
        payload,
        "별표",
        (
            "별표번호",
            "별표가지번호",
            "별표구분",
            "별표제목",
            "별표서식파일링크",
            "별표서식PDF파일링크",
            "별표내용",
        ),
        status,
    ):
        sequence += 1
        rows.append(
            _part_row(
                base,
                sequence,
                "별표",
                {
                    "번호": _field_value(_find_value(source, "별표번호")),
                    "가지번호": _field_value(_find_value(source, "별표가지번호")),
                    "제목": _field_value(_find_value(source, "별표제목")),
                    "내용": _joined_text(_find_value(source, "별표내용"), status, "별표내용"),
                    "파일링크": _field_value(_find_value(source, "별표서식파일링크")),
                    "별표구분": _field_value(_find_value(source, "별표구분")),
                    "별표서식PDF파일링크": _field_value(_find_value(source, "별표서식PDF파일링크")),
                },
            )
        )
        _keep_others(rows[-1], source, rule)
    for source in _part_sources(payload, "첨부파일", ("첨부파일명", "첨부파일링크"), status):
        sequence += 1
        rows.append(
            _part_row(
                base,
                sequence,
                "첨부파일",
                {
                    "제목": _field_value(_find_value(source, "첨부파일명")),
                    "파일링크": _field_value(_find_value(source, "첨부파일링크")),
                },
            )
        )
        _keep_others(rows[-1], source, rule)
    if not rows:
        rows.append(_part_row(base, "", NO_BODY, {}))
    return rows


def _base_fields(rule: Mapping[str, Any]) -> dict[str, Any]:
    """모든 행에 실리는 행정규칙 필드를 정한 순서로 만든다.

    가이드가 이름 지은 필드는 빠졌어도 칸을 유지하고, 이름 붙지 않은 필드는 받은 순서대로
    뒤에 더한다. 사람에 관한 필드와 부분 값을 싣는 필드, 그리고 객체·목록을 담는 껍질은
    여기에 넣지 않는다.
    """
    columns = list(RULE_FIELDS)
    columns.extend(
        name
        for name, value in rule.items()
        if name not in NAMED_FIELDS and not isinstance(value, (Mapping, list))
    )
    return {name: _field_value(rule.get(name)) for name in columns}


def _part_row(
    base: Mapping[str, Any],
    sequence: object,
    label: str,
    slots: Mapping[str, object],
) -> dict[str, Any]:
    """한 부분의 행을 만든다. 부분 칸은 정해진 이름으로 채우고 나머지는 빈칸으로 둔다."""
    row: dict[str, Any] = dict(base)
    row["순서"] = sequence
    row["구분"] = label
    row["번호"] = ""
    row["가지번호"] = ""
    row["제목"] = ""
    row["내용"] = ""
    row["파일링크"] = ""
    for name in EXTRA_PART_FIELDS:
        row[name] = ""
    row.update(slots)
    row["출처"] = SOURCE
    return row


def _article_texts(payload: Mapping[str, Any], status: int) -> list[str]:
    """응답의 모든 조문내용 값을 항목별 글자로 모은다. 항목마다 한 행이 된다."""
    texts: list[str] = []
    for node in _iter_objects(payload):
        value = node.get("조문내용")
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, list):
            texts.extend(
                text for item in value if (text := _joined_text(item, status, "조문내용")).strip()
            )
        else:
            raise _unknown_shape("조문내용", status)
    return texts


def _part_sources(
    payload: Mapping[str, Any],
    key: str,
    sub_fields: Sequence[str],
    status: int,
) -> list[Mapping[str, Any]]:
    """이름 붙은 하위 필드를 가진 객체를 어디에 있든 모두 모은다.

    `key` 아래에 하위 필드를 알아볼 수 없는 값이 있으면 빠뜨리지 않고 오류로 낸다.
    """
    for node in _iter_objects(payload):
        container = node.get(key)
        if container in (None, "", [], {}):
            continue
        for item in container if isinstance(container, list) else [container]:
            if item in (None, "", [], {}):
                continue
            if not isinstance(item, Mapping) or all(
                _find_value(item, name) is _MISSING for name in sub_fields
            ):
                raise _unknown_shape(key, status)
    return [
        part
        for node in _iter_objects(payload)
        if any(name in node for name in sub_fields)
        for part in _split_columns(node, sub_fields)
        if not _is_empty_part(part, sub_fields)
    ]


def _is_empty_part(source: Mapping[str, Any], sub_fields: Sequence[str]) -> bool:
    """하위 필드가 모두 비어 있는 부분인지 본다."""
    return all(_is_empty_value(_find_value(source, name)) for name in sub_fields)


def _is_empty_value(value: object) -> bool:
    """빠졌거나 빈 값인지 본다. 빈 값만 든 목록도 빈 값이다."""
    if value is _MISSING or value in (None, "", {}):
        return True
    return isinstance(value, list) and all(_is_empty_value(item) for item in value)


def _split_columns(source: Mapping[str, Any], sub_fields: Sequence[str]) -> list[Mapping[str, Any]]:
    """부칙과 첨부파일은 필드마다 나란한 목록으로 온다. 같은 자리의 값끼리 묶어 나눈다.

    길이가 다르거나 목록이 아닌 필드가 있으면 짝을 알 수 없으므로 받은 그대로 둔다.
    """
    columns = [source[name] for name in sub_fields if name in source]
    if len(columns) < 2 or not all(isinstance(column, list) for column in columns):
        return [source]
    size = len(columns[0])
    if size == 0 or any(len(column) != size for column in columns):
        return [source]
    return [
        {**source, **{name: source[name][at] for name in sub_fields if name in source}}
        for at in range(size)
    ]


def _keep_others(row: dict[str, Any], source: Mapping[str, Any], rule: Mapping[str, Any]) -> None:
    """안내에 없는 부분 필드를 받은 이름 그대로 남긴다."""
    if source is rule:
        return
    for name, value in source.items():
        if name not in NAMED_FIELDS:
            row.setdefault(name, _field_value(value))


def _joined_text(value: object, status: int, label: str) -> str:
    """글자·글자 목록·글자 목록의 목록을 줄바꿈으로 이어 하나의 글자로 만든다.

    빠졌거나 널인 값은 빈칸이고, 다른 모양은 `ApiError`를 낸다.
    """
    if value is None or value is _MISSING:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        lines: list[str] = []
        for part in value:
            if isinstance(part, str):
                lines.append(part)
            elif isinstance(part, list):
                if any(not isinstance(item, str) for item in part):
                    raise _unknown_shape(label, status)
                lines.extend(part)
            else:
                raise _unknown_shape(label, status)
        return "\n".join(lines)
    raise _unknown_shape(label, status)


def _field_value(value: object) -> object:
    """빠졌거나 널인 필드는 빈칸으로 두고, 나머지는 받은 그대로 둔다."""
    if value is None or value is _MISSING:
        return ""
    return value


def _unknown_shape(label: str, status: int) -> ApiError:
    """정해지지 않은 모양의 본문 값을 만났을 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, f"{label}의 모양을 알 수 없습니다.", status=status)


def _check_rule_id(value: object) -> int:
    """행정규칙 일련번호를 1 이상의 정수로 확인한다(문자열은 ASCII 숫자만)."""
    if isinstance(value, bool):
        raise ValueError("행정규칙 일련번호는 1 이상의 정수여야 합니다.")
    if isinstance(value, int):
        return _positive(value, "행정규칙 일련번호")
    if isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None and number >= 1:
            return number
    raise ValueError("행정규칙 일련번호는 1 이상의 정수여야 합니다.")


def _check_rule_ids(rule_ids: Sequence[object]) -> list[int]:
    """번호 목록을 검사해 중복을 한 번만 남긴다. 검사는 요청을 보내기 전에 끝낸다."""
    if isinstance(rule_ids, (str, bytes)):
        raise ValueError("행정규칙 일련번호 목록이 아닙니다.")
    numbers: list[int] = []
    seen: set[int] = set()
    for value in rule_ids:
        number = _check_rule_id(value)
        if number not in seen:
            seen.add(number)
            numbers.append(number)
    if not numbers:
        raise ValueError("행정규칙 일련번호 목록이 비어 있습니다.")
    return numbers
