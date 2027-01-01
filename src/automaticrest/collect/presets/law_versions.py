"""국가법령정보 프리셋 — 법령의 시행일별 판 목록과 판마다의 전문 수집.

한 법령은 공포·시행일마다 여러 판이 있다. 판 목록은 법령ID(LID)로 `target=eflaw`
목록을, 판의 전문은 법령일련번호(MST)와 시행일자(efYd)로 받는다.
"""

from __future__ import annotations

import csv
import json
import re
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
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
    SEARCH_PATH,
    SERVICE,
    _envelope_text,
    _int_field,
    _xml_envelope_text,
)
from automaticrest.collect.presets.law_text import (
    _BELOW,
    _BRANCH,
    _CTX,
    _NEXT,
    _NUMBER,
    _TEXT,
    SERVICE_PATH,
    _check_law_id,
    _invalid,
    _nodes,
    _text,
    _units,
)
from automaticrest.collect.presets.law_text import SOURCE as SOURCE

LAW_TARGET = "eflaw"
LIST_NW = "1,2,3"
LIST_SORT = "efasc"
DISPLAY = 100
OUTPUT_TYPE = "JSON"
TARGET_PARAM = "target"
TYPE_PARAM = "type"
PAGE_PARAM = "page"
DISPLAY_PARAM = "display"
LID_PARAM = "LID"
NW_PARAM = "nw"
SORT_PARAM = "sort"
MST_PARAM = "MST"
EF_YD_PARAM = "efYd"
TOTAL_COUNT = "totalCnt"
VERSIONS_CSV = "law_versions.csv"
TEXT_DIR = "law_versions_text"

#: 판 목록 한 행의 칸 — 공식 안내(lsEfYdListGuide)가 이름을 붙인 순서.
LIST_FIELDS = (
    "법령일련번호",
    "현행연혁코드",
    "법령명한글",
    "법령약칭명",
    "법령ID",
    "공포일자",
    "공포번호",
    "제개정구분명",
    "소관부처코드",
    "소관부처명",
    "법령구분명",
    "공동부령구분",
    "시행일자",
    "자법타법여부",
    "법령상세링크",
)
#: 판의 전문에서 law_text.py의 칸에 더하는 칸 — 조문이 옮겨진 곳을 알려 주는 값들이 있다.
EXTRA_TEXT_COLUMNS = (
    "조문제개정유형",
    "조문이동이전",
    "조문이동이후",
    "조문변경여부",
    "항제개정유형",
    "항제개정일자문자열",
)
#: 판의 전문 한 행의 칸 — law_text.py의 칸 다음에 더하는 칸을 붙이고 받은때로 끝난다.
TEXT_COLUMNS = (
    "법령ID",
    "법령키",
    "법령일련번호",
    "법령명",
    "법종구분",
    "소관부처",
    "공포일자",
    "공포번호",
    "시행일자",
    "순서",
    "구분",
    *_CTX,
    "내용",
    "조문참고자료",
    *EXTRA_TEXT_COLUMNS,
    "출처",
    "받은때",
)
#: 제개정이유와 개정문의 행 구분과 그 글을 담은 칸.
PLAIN_PARTS = (("제개정이유", "제개정이유내용"), ("개정문", "개정문내용"))

_LIST_FIELD_SET = frozenset(LIST_FIELDS)
_LIST_NAMED = _LIST_FIELD_SET | {TOTAL_COUNT, PAGE_PARAM}
_ARTICLE_SKIP = frozenset({"항", "호", "목"})
_LEVEL_SKIP: dict[str, frozenset[str]] = {
    "항": frozenset({"호", "목"}),
    "호": frozenset({"목"}),
    "목": frozenset(),
}
_NO_SKIP: frozenset[str] = frozenset()
_ARTICLE_USED = frozenset(
    {
        "조문번호",
        "조문가지번호",
        "조문여부",
        "조문제목",
        "조문시행일자",
        "조문내용",
        "조문참고자료",
        "조문제개정유형",
        "조문이동이전",
        "조문이동이후",
        "조문변경여부",
        "항",
        "호",
        "목",
    }
)
_LEVEL_USED = {
    "항": frozenset(
        {"항번호", "항가지번호", "항내용", "항제개정유형", "항제개정일자문자열", "호", "목"}
    ),
    "호": frozenset({"호번호", "호가지번호", "호내용", "목"}),
    "목": frozenset({"목번호", "목가지번호", "목내용"}),
}
_PREAMBLE_USED = frozenset({"부칙공포일자", "부칙공포번호", "부칙내용"})
_INFO_USED = frozenset(
    {
        "법령ID",
        "법령명_한글",
        "법령명한글",
        "법령명",
        "법종구분",
        "소관부처",
        "공포일자",
        "공포번호",
        "시행일자",
    }
)
_ROOT_USED = frozenset(
    {
        "법령키",
        "법령일련번호",
        "기본정보",
        "조문",
        "부칙",
        "별표",
        "개정문내용",
        "제개정이유내용",
        "개정문",
        "제개정이유",
    }
)
#: 공식 안내가 이름을 붙인 칸과 이 모듈이 채우는 칸. 안내에 없는 칸만 따로 열을 만든다.
_NAMED_FIELDS = frozenset(
    {
        "법령ID",
        "공포일자",
        "공포번호",
        "언어",
        "법종구분",
        "법종구분코드",
        "법령명_한글",
        "법령명_한자",
        "법령명약칭",
        "편장절관",
        "소관부처코드",
        "소관부처",
        "전화번호",
        "시행일자",
        "제개정구분",
        "조문시행일자문자열",
        "별표시행일자문자열",
        "별표편집여부",
        "공포법령여부",
        "소관부처명",
        "부서명",
        "부서연락처",
        "공동부령구분",
        "구분코드",
        "조문번호",
        "조문가지번호",
        "조문여부",
        "조문제목",
        "조문시행일자",
        "조문제개정유형",
        "조문이동이전",
        "조문이동이후",
        "조문변경여부",
        "조문내용",
        "항번호",
        "항가지번호",
        "항제개정유형",
        "항제개정일자문자열",
        "항내용",
        "호번호",
        "호가지번호",
        "호내용",
        "목번호",
        "목가지번호",
        "목내용",
        "조문참고자료",
        "부칙공포일자",
        "부칙공포번호",
        "부칙내용",
        "별표번호",
        "별표가지번호",
        "별표구분",
        "별표제목",
        "별표제목문자열",
        "별표시행일자",
        "별표서식파일링크",
        "별표HWP파일명",
        "별표서식PDF파일링크",
        "별표PDF파일명",
        "별표서식이미지파일링크",
        "별표이미지파일명",
        "별표내용",
        "개정문내용",
        "제개정이유내용",
        "법령일련번호",
        "현행연혁코드",
        "법령명한글",
        "법령약칭명",
        "제개정구분명",
        "법령구분명",
        "자법타법여부",
        "법령상세링크",
        "법령키",
        "법령명",
        "순서",
        "구분",
        "내용",
        "출처",
        "받은때",
    }
)
_DATE = re.compile(r"[0-9]{8}", re.ASCII)
_MISSING = object()
_DENIED = "인증에 실패했습니다."
#: 자리를 지켜야 하는 새 칸들 — 예상한 자리 밖에 있으면 조용히 버리지 않고 멈춘다.
_TRACKED_TEXT_FIELDS = frozenset(EXTRA_TEXT_COLUMNS) | frozenset(name for _, name in PLAIN_PARTS)


@dataclass(frozen=True)
class _ListPage:
    """판 목록 응답 한 쪽의 행과 전체 건수, 되돌려받은 쪽 번호."""

    rows: list[dict[str, Any]]
    total_count: int | None
    page_no: int | None


class LawVersionClient:
    """법령 하나의 시행일별 판 목록과 판의 전문을 받는다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_LAW_OC` 환경 변수를 읽는다.
    `clock`을 주면 `받은때`에 쓸 시각을 그 함수에서 읽는다(없으면 지금 시각).
    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """OC와 전송·간격 제한·시계 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout
        self._clock = clock

    def __repr__(self) -> str:
        """OC 값은 끝자리도 보이지 않게 모두 가린다."""
        return f"LawVersionClient(oc={MASK})"

    def versions(self, law_id: str) -> list[dict[str, Any]]:
        """법령 하나의 판 목록을 (법령일련번호, 시행일자)마다 한 행씩 모아 돌려준다.

        한 법령일련번호에 시행일자가 여럿이면(분리 시행) 저마다 한 행으로 남는다.
        똑같은 행이 다시 오면 하나만 남기고, 시행일자·공포일자·공포번호 차례로 정렬한다.
        다른 법령ID의 행이 오면 `ApiError`를 낸다.
        """
        checked = _check_law_id(law_id)
        base = {
            TARGET_PARAM: LAW_TARGET,
            TYPE_PARAM: OUTPUT_TYPE,
            LID_PARAM: checked,
            NW_PARAM: LIST_NW,
            SORT_PARAM: LIST_SORT,
            DISPLAY_PARAM: str(DISPLAY),
        }
        rows: list[dict[str, Any]] = []
        signatures: dict[tuple[str, str], str] = {}
        page_no = 1
        while True:
            page, received_at = self._fetch_page({**base, PAGE_PARAM: str(page_no)})
            check_page_echo(SERVICE, "page", page_no, page.page_no, has_rows=bool(page.rows))
            for raw in page.rows:
                row = _version_row(raw, checked, received_at)
                key = (row["법령일련번호"], row["시행일자"])
                signature = _signature(row)
                if key in signatures:
                    if signatures[key] == signature:
                        continue
                    raise ApiError(
                        SERVICE,
                        INVALID_RESPONSE,
                        "같은 판이 다른 값으로 두 번 왔습니다.",
                        status=HTTP_OK,
                    )
                signatures[key] = signature
                rows.append(row)
            if not page.rows or page.total_count is None:
                break
            if page_no * DISPLAY >= page.total_count:
                break
            next_page = page_no + 1
            check_page_limit(SERVICE, next_page, pages_for(page.total_count, DISPLAY))
            page_no = next_page
        rows.sort(key=_version_sort_key)
        return rows

    def text(
        self,
        mst: int | str,
        ef_yd: str,
        *,
        pub_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """법령일련번호와 시행일자로 한 판의 전문을 행 목록으로 받는다.

        받은 답의 시행일자(그리고 `pub_date`를 주면 공포일자)가 요청한 판과 다르면 `ApiError`다.
        """
        number = _check_mst(mst)
        day = _check_date(ef_yd)
        expected_pub = None if pub_date is None else _check_date(pub_date)
        params = {
            TARGET_PARAM: LAW_TARGET,
            TYPE_PARAM: OUTPUT_TYPE,
            MST_PARAM: number,
            EF_YD_PARAM: day,
        }
        with masked_errors(self._api_key.secret):
            url = self._url(SERVICE_PATH, params)
            self._limiter.wait()
            received_at = _stamp(self._clock)
            status, body = self._transport(url, self._timeout)
            rows = _text_rows_from_body(body, status, number, day, expected_pub, received_at)
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _fetch_page(self, params: Mapping[str, str]) -> tuple[_ListPage, str]:
        """판 목록 한 쪽을 받고 오류 글과 행에서 OC 값을 가린다."""
        with masked_errors(self._api_key.secret):
            url = self._url(SEARCH_PATH, params)
            self._limiter.wait()
            received_at = _stamp(self._clock)
            status, body = self._transport(url, self._timeout)
            page = _version_page_from_body(body, status)
            rows = mask_secret_in_rows(list(page.rows), self._api_key.secret)
        return _ListPage(rows=rows, total_count=page.total_count, page_no=page.page_no), received_at

    def _url(self, path: str, params: Mapping[str, str]) -> str:
        """OC를 붙인 주소를 만든다."""
        query = {KEY_PARAM: self._api_key.secret, **params}
        return f"{BASE_URL}{path}?{urllib.parse.urlencode(query)}"


def collect_law_versions(
    out_dir: Path,
    law_id: str,
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
    clock: Callable[[], datetime] | None = None,
    timeout: float = 30.0,
) -> Path:
    """법령 하나의 판 목록과 판마다의 전문을 저장하고 `law_versions.csv`의 경로를 돌려준다.

    판 목록은 `law_versions.csv`로, 판의 전문은 `law_versions_text/` 아래에
    `{법령일련번호}_{시행일자}.csv`로 하나씩 나눠 저장한다. 이미 있는 판의 파일은
    다시 받지 않지만, 아직 시행 전인 판(시행예정)은 내용이 바뀔 수 있어 매번 다시 받는다.
    시행 전에 받아 둔 파일도 시행 뒤에 한 번 더 받는다. 판 목록이 비면 `ApiError`를 내고
    이전에 저장한 목록을 그대로 둔다.
    판마다 따로 원자적으로 저장하므로 중간에 멈춰도 끝난 파일은 남고 반쪽 파일은 남지 않는다.
    """
    checked = _check_law_id(law_id)
    client = LawVersionClient(
        oc, transport=transport, limiter=limiter, timeout=timeout, clock=clock
    )
    rows = client.versions(checked)
    if not rows:
        raise ApiError(SERVICE, INVALID_RESPONSE, "판 목록이 비었습니다.", status=HTTP_OK)
    list_path = write_rows_csv(rows, Path(out_dir) / VERSIONS_CSV)
    today = _utc_moment(clock).strftime("%Y%m%d")
    directory = Path(out_dir) / TEXT_DIR
    for row in rows:
        serial = row["법령일련번호"]
        ef_yd = row["시행일자"]
        path = directory / f"{serial}_{ef_yd}.csv"
        if (
            path.exists()
            and not _not_yet_in_force(row, today)
            and not _saved_before_in_force(path, ef_yd)
        ):
            continue
        rows_text = client.text(serial, ef_yd, pub_date=row["공포일자"] or None)
        write_rows_csv(rows_text, path)
    return list_path


def _saved_before_in_force(path: Path, ef_yd: str) -> bool:
    """저장해 둔 판의 파일이 시행 전에 받은 것인지 본다(받은때를 못 읽어도 참)."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        first = next(csv.DictReader(stream), None)
    received = "" if first is None else first.get("받은때") or ""
    return received[:10].replace("-", "") <= ef_yd


def _check_mst(value: object) -> str:
    """법령일련번호가 1 이상의 정수인지 확인하고 숫자 글자로 돌려준다."""
    if isinstance(value, bool):
        raise ValueError("법령일련번호는 1 이상의 정수여야 합니다.")
    if isinstance(value, int):
        if value >= 1:
            return str(value)
    elif isinstance(value, str):
        number = ascii_int(value.strip())
        if number is not None and number >= 1:
            return str(number)
    raise ValueError("법령일련번호는 1 이상의 정수여야 합니다.")


def _check_date(value: object) -> str:
    """날짜가 YYYYMMDD 꼴이고 실제로 있는 날인지 확인한다."""
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError("날짜는 YYYYMMDD 형식이어야 합니다.")
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError as exc:
        raise ValueError("날짜가 실제로 존재하지 않습니다.") from exc
    return value


def _utc_moment(clock: Callable[[], datetime] | None) -> datetime:
    """시계에서 지금 시각을 읽어 UTC로 맞춘다(시간대가 없으면 UTC로 본다)."""
    moment = datetime.now(timezone.utc) if clock is None else clock()
    if not isinstance(moment, datetime):
        raise ValueError("시계는 날짜·시각을 돌려주어야 합니다.")
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _stamp(clock: Callable[[], datetime] | None) -> str:
    """`받은때`에 적을 UTC 시각 글자를 만든다."""
    return _utc_moment(clock).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iter_dicts(root: object) -> Iterator[Mapping[str, Any]]:
    """객체를 문서 순서대로 깊이 우선 탐색한다."""
    pending: list[object] = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def _find_section(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """전체 건수나 쪽 번호를 가진 객체를 문서 순서대로 찾는다."""
    for node in _iter_dicts(payload):
        if TOTAL_COUNT in node or PAGE_PARAM in node:
            return node
    return None


def _row_seeds(root: object, fields: frozenset[str]) -> list[Mapping[str, Any]]:
    """이름 있는 칸을 가진 객체를 문서 순서대로 모은다(행 안쪽은 다시 보지 않는다)."""
    seeds: list[Mapping[str, Any]] = []
    stack: list[object] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            if fields.intersection(node):
                seeds.append(node)
                continue
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return seeds


def _look(
    value: Any,
    name: str,
    skip: frozenset[str] = _NO_SKIP,
    hits: dict[str, int] | None = None,
) -> Any:
    """객체 자신부터 안쪽까지 `skip` 밖에서 이름이 같은 첫 값을 찾는다. 없으면 `_MISSING`.

    `hits`를 주면 찾은 이름을 그 사전에 하나씩 센다.
    """
    if isinstance(value, Mapping):
        if name in value:
            if hits is not None:
                hits[name] = hits.get(name, 0) + 1
            return value[name]
        for key, item in value.items():
            if key in skip:
                continue
            found = _look(item, name, skip, hits)
            if found is not _MISSING:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _look(item, name, skip, hits)
            if found is not _MISSING:
                return found
    return _MISSING


def _cell_text(value: Any, status: int) -> str:
    """찾은 값을 글자로 읽는다. 없거나 null이면 빈 글자, `content`를 가진 객체도 받는다."""
    if value is _MISSING or value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Mapping):
        content = value.get("content")
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, int) and not isinstance(content, bool):
            return str(content)
    raise _invalid("값의 모양이 정해진 것과 다릅니다.", status)


def _found_text(
    node: Any,
    name: str,
    status: int,
    skip: frozenset[str] = _NO_SKIP,
    hits: dict[str, int] | None = None,
) -> str:
    """이름이 같은 값을 찾아 글자로 읽는다. 없으면 빈 글자."""
    return _cell_text(_look(node, name, skip, hits), status)


def _raw(node: Any, name: str, skip: frozenset[str] = _NO_SKIP) -> Any:
    """이름이 같은 값을 찾되 없으면 `None`으로 돌려준다."""
    value = _look(node, name, skip)
    return None if value is _MISSING else value


def _extra_cell(value: Any) -> str | None:
    """안내에 없는 값을 제 칸에 담을 글자로 바꾼다. 구조값이면 `None`(칸을 만들지 않는다)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Mapping):
        content = value.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, int) and not isinstance(content, bool):
            return str(content)
    return None


def _extra_columns(source: Mapping[str, Any], used: frozenset[str]) -> dict[str, str]:
    """안내에 없는 칸을 따로 모아 돌려준다(이름 있는 칸과 이미 쓴 칸은 건너뛴다)."""
    extras: dict[str, str] = {}
    for name, value in source.items():
        if not isinstance(name, str) or name in used or name in _NAMED_FIELDS:
            continue
        text = _extra_cell(value)
        if text is not None:
            extras[name] = text
    return extras


def _signature(row: Mapping[str, Any]) -> str:
    """행 둘이 똑같은지 견줄 글자. 받은때는 요청마다 달라 견주지 않는다."""
    compared = {name: value for name, value in row.items() if name != "받은때"}
    return json.dumps(compared, ensure_ascii=False, sort_keys=True, default=str)


def _same_number(left: str, right: str) -> bool:
    """앞의 0을 뺀 숫자끼리 같은지 견준다."""
    left_number = ascii_int(left.strip())
    right_number = ascii_int(right.strip())
    if left_number is None or right_number is None:
        return left.strip() == right.strip()
    return left_number == right_number


def _error_message(payload: Mapping[str, Any]) -> str | None:
    """응답 또는 중첩된 `Response` 객체에서 오류 문구를 찾는다."""
    for candidate in (payload, payload.get("Response")):
        if isinstance(candidate, Mapping):
            message = _envelope_text(candidate)
            if message is not None:
                return message
    return None


def _denied_message(body: bytes, payload: Mapping[str, Any] | None) -> str | None:
    """HTTP 200으로 온 인증 오류 응답이면 안내 글을 돌려주고, 아니면 `None`."""
    if payload is not None:
        return _error_message(payload)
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


def _version_page_from_body(body: bytes, status: int) -> _ListPage:
    """판 목록 응답 본문을 한 쪽으로 푼다. 오류 모양이나 해석 못 한 본문은 `ApiError`."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = None if payload is None else _error_message(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    message = _denied_message(body, payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    if payload is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    section = _find_section(payload)
    total = None if section is None else _int_field(section, TOTAL_COUNT, status)
    page_no = None if section is None else _int_field(section, PAGE_PARAM, status)
    raw_rows = [dict(node) for node in _row_seeds(payload, _LIST_FIELD_SET)]
    if not raw_rows and not _contains_named(payload):
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 판 목록이 없습니다.", status=status)
    if total is not None and total > 0 and not raw_rows:
        raise ApiError(
            SERVICE, INVALID_RESPONSE, "응답에서 판 목록을 찾지 못했습니다.", status=status
        )
    return _ListPage(rows=raw_rows, total_count=total, page_no=page_no)


def _contains_named(payload: Mapping[str, Any]) -> bool:
    """응답 어디엔가 이 API의 칸 이름이 있는지 본다."""
    return any(_LIST_NAMED.intersection(node) for node in _iter_dicts(payload))


def _version_row(
    raw: Mapping[str, Any], law_id: str, received_at: str, status: int = HTTP_OK
) -> dict[str, Any]:
    """판 한 행을 정해진 칸 순서로 만들고, 다른 법령의 행이면 `ApiError`를 낸다."""
    row: dict[str, Any] = {name: _found_text(raw, name, status) for name in LIST_FIELDS}
    row["법령일련번호"] = row["법령일련번호"].strip()
    row["시행일자"] = row["시행일자"].strip()
    row["공포일자"] = row["공포일자"].strip()
    if not _same_number(row["법령ID"], law_id):
        raise ApiError(
            SERVICE, INVALID_RESPONSE, "응답의 법령ID가 요청한 법령과 다릅니다.", status=status
        )
    if ascii_int(row["법령일련번호"]) is None:
        raise ApiError(
            SERVICE,
            INVALID_RESPONSE,
            "응답의 법령일련번호가 없거나 숫자가 아닙니다.",
            status=status,
        )
    if not _is_date(row["시행일자"]):
        raise ApiError(
            SERVICE, INVALID_RESPONSE, "응답의 시행일자가 없거나 날짜가 아닙니다.", status=status
        )
    for name, value in raw.items():
        if not isinstance(name, str) or name in _LIST_NAMED or name in row:
            continue
        text = _extra_cell(value)
        if text is not None:
            row[name] = text
    row["출처"] = SOURCE
    row["받은때"] = received_at
    return row


def _is_date(token: str) -> bool:
    """YYYYMMDD 꼴의 실제로 있는 날인지 본다."""
    if _DATE.fullmatch(token) is None:
        return False
    try:
        datetime.strptime(token, "%Y%m%d")
    except ValueError:
        return False
    return True


def _version_sort_key(row: Mapping[str, Any]) -> tuple[str, str, tuple[int, int, str]]:
    """시행일자, 공포일자, 공포번호 차례로 견줄 열쇠."""
    return (row["시행일자"], row["공포일자"], _number_key(row["공포번호"]))


def _number_key(token: str) -> tuple[int, int, str]:
    """공포번호를 숫자로 견줄 수 있으면 숫자로, 아니면 글자로 견줄 열쇠."""
    number = ascii_int(token.strip())
    if number is not None:
        return (0, number, "")
    return (1, 0, token)


def _not_yet_in_force(row: Mapping[str, Any], today: str) -> bool:
    """아직 시행 전이라 내용이 바뀔 수 있는 판인지 본다."""
    code = row.get("현행연혁코드")
    if isinstance(code, str):
        if "시행예정" in code:
            return True
        if code.strip() in ("현행", "연혁"):
            return False
    return str(row.get("시행일자", "")) > today


def _text_rows_from_body(
    body: bytes,
    status: int,
    mst: str,
    ef_yd: str,
    pub_date: str | None,
    received_at: str,
) -> list[dict[str, Any]]:
    """판의 전문 응답을 행 목록으로 푼다. 요청한 판과 다르면 `ApiError`를 낸다."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = None if payload is None else _error_message(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    message = _denied_message(body, payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    if payload is None:
        raise _invalid(_UNREADABLE_RESPONSE, status)
    root = _law_object(payload, status)
    info = _info_object(root, status)
    base = _base_fields(root, info, mst, status)
    _check_version(base, mst, ef_yd, pub_date, status)
    extras = {**_extra_columns(root, _ROOT_USED), **_extra_columns(info, _INFO_USED)}
    rows: list[dict[str, Any]] = []
    hits: dict[str, int] = {}
    for unit in _sections(root, "조문", "조문단위", status):
        _add_article(unit, base, extras, rows, received_at, status, hits)
    for unit in _sections(root, "부칙", "부칙단위", status):
        _add_preamble(unit, base, extras, rows, received_at, status)
    if not rows:
        raise _invalid("판의 전문에 조문과 부칙이 없습니다.", status)
    for kind, name in PLAIN_PARTS:
        found = _look(payload, name, hits=hits)
        if found is not _MISSING:
            _row(base, _empty_context(), kind, _long_text(found, status), extras, received_at, rows)
    _check_consumed(payload, hits, status)
    return rows


def _check_consumed(payload: Mapping[str, Any], hits: Mapping[str, int], status: int) -> None:
    """응답에 있는 새 칸이 모두 예상한 자리에서 읽혔는지 본다(남으면 `ApiError`)."""
    counts: dict[str, int] = {}
    for node in _iter_dicts(payload):
        for key in node:
            if key in _TRACKED_TEXT_FIELDS:
                counts[key] = counts.get(key, 0) + 1
    if any(counts.get(name, 0) > hits.get(name, 0) for name in counts):
        raise ApiError(
            SERVICE,
            INVALID_RESPONSE,
            "이름 있는 칸을 예상한 자리에서 찾지 못했습니다.",
            status=status,
        )


def _law_object(payload: Mapping[str, Any], status: int) -> dict[str, Any]:
    """응답에서 법령 객체를 꺼낸다. 하나짜리 목록으로 와도 받는다."""
    root = payload.get("법령")
    if isinstance(root, list) and len(root) == 1:
        root = root[0]
    if not isinstance(root, dict):
        raise _invalid("응답에 법령 정보가 없습니다.", status)
    return {str(key): value for key, value in root.items()}


def _info_object(root: Mapping[str, Any], status: int) -> Mapping[str, Any]:
    """기본정보 객체를 찾는다. 다른 자리에 있으면 찾아 쓰고, 없으면 `ApiError`다."""
    info = root.get("기본정보")
    if isinstance(info, list) and len(info) == 1:
        info = info[0]
    if isinstance(info, dict):
        return info
    if any(name in root for name in ("법령ID", "법령명_한글", "법령명한글", "공포일자")):
        return root
    for node in _iter_dicts(root):
        if node is not root and any(name in node for name in ("법령ID", "법령명_한글")):
            return node
    raise _invalid("응답에 기본정보가 없습니다.", status)


def _base_fields(
    root: dict[str, Any], info: Mapping[str, Any], mst: str, status: int
) -> dict[str, str]:
    """law_text.py와 같은 기본정보 칸에 법령일련번호를 더해 만든다."""
    name = _found_text(info, "법령명_한글", status)
    for alias in ("법령명한글", "법령명"):
        if name:
            break
        name = _found_text(info, alias, status)
    return {
        "법령ID": _field(info, root, "법령ID", status),
        "법령키": _found_text(root, "법령키", status),
        "법령일련번호": _found_text(root, "법령일련번호", status).strip() or mst,
        "법령명": name,
        "법종구분": _found_text(info, "법종구분", status),
        "소관부처": _found_text(info, "소관부처", status),
        "공포일자": _field(info, root, "공포일자", status).strip(),
        "공포번호": _field(info, root, "공포번호", status),
        "시행일자": _field(info, root, "시행일자", status).strip(),
    }


def _field(info: Mapping[str, Any], root: Mapping[str, Any], name: str, status: int) -> str:
    """기본정보에서 값을 찾고, 없으면 법령 객체에서 찾는다."""
    value = _found_text(info, name, status)
    if value:
        return value
    return _found_text(root, name, status)


def _check_version(
    base: Mapping[str, str], mst: str, ef_yd: str, pub_date: str | None, status: int
) -> None:
    """받은 답이 요청한 판인지 시행일자·공포일자·법령일련번호로 견준다."""
    message = "요청한 판과 다른 판이 돌아왔습니다."
    if not _same_number(base["법령일련번호"], mst):
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)
    if base["시행일자"] != ef_yd:
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)
    if pub_date is not None and base["공포일자"] != pub_date:
        raise ApiError(SERVICE, INVALID_RESPONSE, message, status=status)


def _sections(root: dict[str, Any], name: str, unit_key: str, status: int) -> list[Any]:
    """`조문`·`부칙` 안의 단위 목록. 한 객체로 와도 감싸고, 없으면 빈 목록이다."""
    section = root.get(name)
    if section is None:
        return []
    if isinstance(section, list):
        return section
    return _units(root, name, unit_key, status)


def _empty_context() -> dict[str, str]:
    """조문과 상관없는 행에 채울 빈 문맥."""
    return dict.fromkeys((*_CTX, *EXTRA_TEXT_COLUMNS), "")


def _row(
    base: Mapping[str, str],
    ctx: Mapping[str, str],
    kind: str,
    content: str,
    extras: Mapping[str, str],
    received_at: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """부모의 값을 물려받은 행 하나를 만들어 붙이고 돌려준다."""
    row: dict[str, Any] = {**base, "순서": len(rows) + 1, "구분": kind}
    row.update({name: ctx[name] for name in _CTX})
    row["내용"] = content
    row["조문참고자료"] = ""
    row.update({name: ctx[name] for name in EXTRA_TEXT_COLUMNS})
    for name, value in extras.items():
        if name not in row:
            row[name] = value
    row["출처"] = SOURCE
    row["받은때"] = received_at
    rows.append(row)
    return row


def _add_article(
    unit: Any,
    base: Mapping[str, str],
    base_extras: Mapping[str, str],
    rows: list[dict[str, Any]],
    received_at: str,
    status: int,
    hits: dict[str, int],
) -> None:
    """조문단위 하나를 행과 그 아래 항·호·목 행으로 만든다."""
    if not isinstance(unit, dict):
        raise _invalid("조문단위가 객체가 아닙니다.", status)
    skip = _ARTICLE_SKIP
    heading = _found_text(unit, "조문여부", status, skip) == "전문"
    title = _found_text(unit, "조문제목", status, skip)
    ctx = {
        "조문번호": _found_text(unit, "조문번호", status, skip),
        "조문가지번호": _found_text(unit, "조문가지번호", status, skip),
        **dict.fromkeys((*_NUMBER.values(), *_BRANCH.values()), ""),
        "조문제목": "" if heading else title,
        "조문시행일자": _found_text(unit, "조문시행일자", status, skip),
        "조문제개정유형": _found_text(unit, "조문제개정유형", status, skip, hits),
        "조문이동이전": _found_text(unit, "조문이동이전", status, skip, hits),
        "조문이동이후": _found_text(unit, "조문이동이후", status, skip, hits),
        "조문변경여부": _found_text(unit, "조문변경여부", status, skip, hits),
        "항제개정유형": "",
        "항제개정일자문자열": "",
    }
    extras = {**base_extras, **_extra_columns(unit, _ARTICLE_USED)}
    content = _text(_raw(unit, "조문내용", skip), status)
    row = _row(base, ctx, "제목" if heading else "조", content, extras, received_at, rows)
    row["조문참고자료"] = _text(_raw(unit, "조문참고자료", skip), status)
    child = {**ctx, "조문제목": title}
    for level in ("항", "호", "목"):
        if level in unit:
            _add_level(
                _nodes(unit[level], status),
                level,
                child,
                extras,
                base,
                rows,
                received_at,
                status,
                hits,
            )


def _add_level(
    nodes: list[Any],
    level: str,
    ctx: Mapping[str, str],
    extras: Mapping[str, str],
    base: Mapping[str, str],
    rows: list[dict[str, Any]],
    received_at: str,
    status: int,
    hits: dict[str, int],
) -> None:
    """항·호·목 단위들을 차례로 행으로 만들고 아래 단계로 내려간다."""
    skip = _LEVEL_SKIP[level]
    for node in nodes:
        if not isinstance(node, dict):
            raise _invalid("조문 아래 부분이 객체가 아닙니다.", status)
        number = _found_text(node, _NUMBER[level], status, skip)
        body = _text(_raw(node, _TEXT[level], skip), status)
        if any(key in node for key in _NUMBER if key not in _BELOW[level]):
            raise _invalid("조문 아래 부분의 모양이 정해진 것과 다릅니다.", status)
        branch = _found_text(node, _BRANCH[level], status, skip)
        here = {**ctx, _NUMBER[level]: number, _BRANCH[level]: branch}
        if level == "항":
            here["항제개정유형"] = _found_text(node, "항제개정유형", status, skip, hits)
            here["항제개정일자문자열"] = _found_text(node, "항제개정일자문자열", status, skip, hits)
        here_extras = {**extras, **_extra_columns(node, _LEVEL_USED[level])}
        if number or body:
            _row(base, here, level, body, here_extras, received_at, rows)
        lower = _NEXT.get(level)
        if lower is not None and lower in node:
            _add_level(
                _nodes(node[lower], status),
                lower,
                here,
                here_extras,
                base,
                rows,
                received_at,
                status,
                hits,
            )
        if level == "항" and "목" in node:
            _add_level(
                _nodes(node["목"], status),
                "목",
                here,
                here_extras,
                base,
                rows,
                received_at,
                status,
                hits,
            )


def _add_preamble(
    unit: Any,
    base: Mapping[str, str],
    base_extras: Mapping[str, str],
    rows: list[dict[str, Any]],
    received_at: str,
    status: int,
) -> None:
    """부칙단위 하나를 부칙 행으로 만든다."""
    if not isinstance(unit, dict):
        raise _invalid("부칙단위가 객체가 아닙니다.", status)
    extras = {**base_extras, **_extra_columns(unit, _PREAMBLE_USED)}
    row = _row(
        base,
        _empty_context(),
        "부칙",
        _text(_raw(unit, "부칙내용"), status),
        extras,
        received_at,
        rows,
    )
    row["부칙공포일자"] = _found_text(unit, "부칙공포일자", status)
    row["부칙공포번호"] = _found_text(unit, "부칙공포번호", status)


def _long_text(value: Any, status: int) -> str:
    """제개정이유·개정문의 글을 읽는다. `content`를 가진 객체도 받는다."""
    if isinstance(value, Mapping) and "content" in value:
        return _long_text(value["content"], status)
    return _text(value, status)
