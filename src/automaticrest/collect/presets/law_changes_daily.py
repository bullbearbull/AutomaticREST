"""국가법령정보 법령 변경·삭제 일별 수집 프리셋.

받은 자료를 쓸 때는 출처를 표시한다. 요청을 보내는 IP나 도메인을 등록해야 한다.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    check_page_echo,
    check_page_limit,
    decode_json,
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
    DEFAULT_DISPLAY,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_PARAM,
    OUTPUT_TYPE,
    PAGE_PARAM,
    SEARCH_PATH,
    SERVICE,
    TOTAL_COUNT,
    _envelope_text,
    _int_field,
)
from automaticrest.collect.presets.law_go_kr import KEY_ENV_VAR as LAW_KEY_ENV_VAR

CHANGED_TARGET = "lsHstInf"
DELETED_TARGET = "delHst"
REG_DT_PARAM = "regDt"
KIND_PARAM = "knd"
FROM_PARAM = "frmDt"
TO_PARAM = "toDt"
DISPLAY_PARAM = "display"
TYPE_PARAM = "type"
SOURCE = "법제처 국가법령정보센터"
KEY_ENV_VAR = LAW_KEY_ENV_VAR
MAX_CHANGE_DAYS = 366

CHANGED_FIELDS = (
    "법령일련번호",
    "현행연혁코드",
    "법령명한글",
    "법령ID",
    "공포일자",
    "공포번호",
    "제개정구분명",
    "소관부처코드",
    "소관부처명",
    "법령구분명",
    "시행일자",
    "자법타법여부",
    "법령상세링크",
)
DELETED_FIELDS = ("일련번호", "구분명", "삭제일자")
KINDS = {"법령": "1", "행정규칙": "2", "자치법규": "3", "학칙공단": "13"}
_DATE = re.compile(r"[0-9]{8}", re.ASCII)
_DENIED = "인증에 실패했습니다."


class LawChangeClient:
    """국가법령정보 법령 변경·삭제 API를 표준 라이브러리만으로 호출한다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_LAW_OC` 환경 변수를 읽는다.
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
        """OC와 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 모두 가린다."""
        return f"LawChangeClient(oc={MASK})"

    def changed(self, day_from: str, day_to: str) -> list[dict[str, Any]]:
        """첫 날부터 마지막 날까지 매일 변경 법령을 모아 돌려준다."""
        start, end = _changed_dates(day_from, day_to)
        rows: list[dict[str, Any]] = []
        day = start
        while day <= end:
            params = {
                "target": CHANGED_TARGET,
                REG_DT_PARAM: day.strftime("%Y%m%d"),
                DISPLAY_PARAM: str(DEFAULT_DISPLAY),
            }
            for row in self._search(params, CHANGED_FIELDS):
                rows.append({"변경일": day.strftime("%Y%m%d"), **row})
            day += dt.timedelta(days=1)
        return rows

    def deleted(self, day_from: str, day_to: str, kind: str | None = None) -> list[dict[str, Any]]:
        """기간 안의 삭제 이력을 구분 이름으로 골라 돌려준다."""
        start, end = _date_range(day_from, day_to)
        params = {
            "target": DELETED_TARGET,
            FROM_PARAM: start.strftime("%Y%m%d"),
            TO_PARAM: end.strftime("%Y%m%d"),
            DISPLAY_PARAM: str(DEFAULT_DISPLAY),
        }
        if kind is not None:
            params[KIND_PARAM] = _check_kind(kind)
        return self._search(params, DELETED_FIELDS)

    def _search(self, base: Mapping[str, str], fields: tuple[str, ...]) -> list[dict[str, Any]]:
        """한 페이지씩 받아 총 건수까지 모고 비밀값을 가린다."""
        rows: list[dict[str, Any]] = []
        page_no = 1
        while True:
            page = self._fetch({**base, PAGE_PARAM: str(page_no)}, fields)
            check_page_echo(SERVICE, "page", page_no, page[1], has_rows=bool(page[0]))
            rows.extend(page[0])
            total = page[2]
            if not page[0] or total is None or page_no * DEFAULT_DISPLAY >= total:
                return mask_secret_in_rows(rows, self._api_key.secret)
            next_page = page_no + 1
            check_page_limit(SERVICE, next_page, pages_for(total, DEFAULT_DISPLAY))
            page_no = next_page

    def _fetch(
        self, params: Mapping[str, str], fields: tuple[str, ...]
    ) -> tuple[list[dict[str, Any]], int | None, int | None]:
        """한 쪽을 요청하고 행·쪽 번호·전체 건수를 해석한다."""
        with masked_errors(self._api_key.secret):
            query = {KEY_PARAM: self._api_key.secret, **params, TYPE_PARAM: OUTPUT_TYPE}
            url = f"{BASE_URL}{SEARCH_PATH}?{urllib.parse.urlencode(query)}"
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            return _page_from_body(body, status, fields)


def collect_law_changes_daily(
    out_dir: Path,
    day_from: str,
    day_to: str,
    *,
    kind: str | None = None,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> tuple[Path, Path]:
    """변경·삭제 결과를 두 CSV로 저장하고 경로 두 개를 돌려준다."""
    _changed_dates(day_from, day_to)
    if kind is not None:
        _check_kind(kind)
    client = LawChangeClient(oc, transport=transport, limiter=limiter)
    changed = client.changed(day_from, day_to)
    deleted = client.deleted(day_from, day_to, kind)
    changed_path = Path(out_dir) / "law_changed.csv"
    deleted_path = Path(out_dir) / "law_deleted.csv"
    _write_csv(changed, changed_path, ("변경일", *CHANGED_FIELDS, "출처"))
    _write_csv(deleted, deleted_path, (*DELETED_FIELDS, "출처"))
    return changed_path, deleted_path


def plan_updates(
    changed: Sequence[Mapping[str, Any]],
    deleted: Sequence[Mapping[str, Any]],
    known: Sequence[str | int],
) -> dict[str, list[int]]:
    """변경·삭제 행과 보유 목록으로 갱신 계획을 만든다."""
    known_numbers = {_number(value) for value in known}
    deleted_laws = {_number(row.get("일련번호")) for row in deleted if row.get("구분명") == "법령"}
    changed_numbers = {_number(row.get("법령일련번호")) for row in changed}
    changed_numbers.difference_update(deleted_laws)
    return {
        "fetch": sorted(changed_numbers - known_numbers),
        "again": sorted(changed_numbers & known_numbers),
        "remove": sorted(deleted_laws & known_numbers),
    }


def _changed_dates(day_from: str, day_to: str) -> tuple[dt.date, dt.date]:
    """변경 조회 기간은 유효한 날짜이며 최대 366일이다."""
    start, end = _date_range(day_from, day_to)
    if (end - start).days + 1 > MAX_CHANGE_DAYS:
        raise ValueError("변경 조회 기간은 최대 366일입니다.")
    return start, end


def _date_range(day_from: str, day_to: str) -> tuple[dt.date, dt.date]:
    """YYYYMMDD 날짜와 시작·끝 순서를 확인한다."""
    start = _date(day_from)
    end = _date(day_to)
    if start > end:
        raise ValueError("시작일은 종료일보다 뒤일 수 없습니다.")
    return start, end


def _date(value: str) -> dt.date:
    """실제로 존재하는 YYYYMMDD 날짜인지 확인한다."""
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다.")
    try:
        return dt.date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError as exc:
        raise ValueError("날짜는 실제로 존재해야 합니다.") from exc


def _check_kind(kind: str) -> str:
    """삭제 이력 구분 이름을 API 코드로 바꾼다."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError(f"kind은 {', '.join(KINDS)} 중 하나여야 합니다.")
    return KINDS[kind]


def _number(value: Any) -> int:
    """정수와 ASCII 숫자 문자열을 같은 정수로 읽는다."""
    if isinstance(value, bool):
        raise ValueError("법령일련번호는 정수여야 합니다.")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        token = value.strip()
        if token and token.isascii() and token.isdigit():
            return int(token)
    raise ValueError("법령일련번호는 정수여야 합니다.")


def _page_from_body(
    body: bytes, status: int, fields: tuple[str, ...]
) -> tuple[list[dict[str, Any]], int | None, int | None]:
    """응답에서 행과 페이지 정보를 찾아 해석한다."""
    payload = decode_json(body)
    mapping = payload if isinstance(payload, Mapping) else None
    if status != HTTP_OK:
        if mapping is None:
            message = _xml_envelope_text(body)
        else:
            message = _envelope_text(mapping) or _nested_envelope_text(mapping)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        if _error_page(body):
            raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
        envelope = _xml_envelope_text(body)
        if envelope is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    if mapping is None:
        envelope = None
    else:
        envelope = _envelope_text(mapping) or _nested_envelope_text(mapping)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    section = _find_section(payload)
    total = None if section is None else _int_field(section, TOTAL_COUNT, status)
    page_no = None if section is None else _int_field(section, PAGE_PARAM, status)
    raw_rows = _extract_rows(payload, fields, status)
    if total is not None and total > 0 and not raw_rows:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 행 목록이 없습니다.", status=status)
    if total is None and not raw_rows:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 목록 필드가 없습니다.", status=status)
    rows = [_normalise_row(row, fields) for row in raw_rows]
    return rows, page_no, total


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
    """`Response` 아래에 겹쳐 온 인증 실패 응답이면 두 글을 이어 돌려준다."""
    nested = payload.get("Response")
    return _envelope_text(nested) if isinstance(nested, Mapping) else None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "errorpage", "error500", "오류페이지")
    )


def _find_section(payload: object) -> dict[str, Any] | None:
    """전체 건수나 쪽 번호를 가진 첫 객체를 찾는다."""
    pending = [payload]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            if TOTAL_COUNT in node or PAGE_PARAM in node:
                return {str(key): value for key, value in node.items()}
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return None


def _extract_rows(payload: object, fields: tuple[str, ...], status: int) -> list[dict[str, Any]]:
    """예상하지 못한 자리에서도 행을 찾고 섞인 목록은 오류로 낸다."""
    if isinstance(payload, Mapping):
        if _is_row(payload, fields):
            return [{str(key): value for key, value in payload.items()}]
        rows: list[dict[str, Any]] = []
        for value in payload.values():
            rows.extend(_extract_rows(value, fields, status))
        return rows
    if isinstance(payload, list):
        direct = [item for item in payload if isinstance(item, Mapping) and _is_row(item, fields)]
        if direct:
            if len(direct) != len(payload):
                raise ApiError(
                    SERVICE,
                    INVALID_RESPONSE,
                    "행 목록에 객체가 아닌 값이 있습니다.",
                    status=status,
                )
            return [{str(key): value for key, value in item.items()} for item in direct]
        rows = []
        for item in payload:
            rows.extend(_extract_rows(item, fields, status))
        return rows
    return []


def _is_row(node: Mapping[str, Any], fields: tuple[str, ...]) -> bool:
    """안내 필드 가운데 하나라도 있는지 본다."""
    return any(field in node for field in fields)


def _normalise_row(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """안내 필드를 채우고 모르는 필드는 보존한다."""
    normalised: dict[str, Any] = {field: _value(row.get(field)) for field in fields}
    for field, value in row.items():
        if field not in fields and field not in {"변경일", "출처"}:
            normalised[field] = _value(value)
    normalised["출처"] = SOURCE
    return normalised


def _value(value: Any) -> Any:
    """없거나 null인 필드만 빈 문자열로 바꾼다."""
    return "" if value is None else value


def _write_csv(rows: Sequence[Mapping[str, Any]], path: Path, header: tuple[str, ...]) -> None:
    """행이 없어도 제목 행이 있는 CSV를 저장한다."""
    if rows:
        write_rows_csv(rows, path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerow(header)
