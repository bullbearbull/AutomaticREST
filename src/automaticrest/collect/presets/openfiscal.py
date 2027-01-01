"""열린재정 프리셋 — 예산·국세·집행·국가채무·국유재산 수집.

열린재정의 Open API를 부른다. 요청은 모두
`<BASE_URL>/<API 이름>?Key=<인증키>&Type=json&pIndex=<쪽>&pSize=<건수>` 모양이고, API마다 검색
인자가 더 붙는다. 한 번에 1,000건까지 받으므로 `list_total_count`까지 쪽을 넘긴다.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    ApiError,
    ApiLimitExceeded,
    RateLimiter,
    Transport,
    check_page_limit,
    check_row_count,
    decode_json,
    mask_secret_in_rows,
    masked_errors,
    pages_for,
    read_int,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)

SERVICE = "openfiscal"
BASE_URL = "https://openapi.openfiscaldata.go.kr"
KEY_ENV_VAR = "AUTOMATICREST_OPENFISCAL_API_KEY"
KEY_PARAM = "Key"

TYPE_PARAM = "Type"
JSON_TYPE = "json"
PAGE_PARAM = "pIndex"
SIZE_PARAM = "pSize"
#: 한 번에 받을 수 있는 최대 건수. 넘기면 ERROR-336이 온다.
ROWS_PER_REQUEST = 1000

HTTP_OK = 200
#: 열린재정은 정상 응답을 201로 보내기도 한다.
HTTP_CREATED = 201
CODE_OK = "INFO-000"
CODE_NO_DATA = "INFO-200"
CODE_LIMIT_EXCEEDED = "ERROR-337"
INVALID_RESPONSE = "invalid-response"
UNREADABLE_RESPONSE = "응답을 해석하지 못했습니다."

#: 열린재정이 알려 주는 결과 코드별 기본 메시지.
MESSAGE_CODES: dict[str, str] = {
    "INFO-000": "정상 처리되었습니다.",
    "INFO-200": "해당하는 데이터가 없습니다.",
    "INFO-300": "관리자에 의해 인증키 사용이 제한되었습니다.",
    "ERROR-290": "인증키가 유효하지 않습니다. 인증키를 확인해 주세요.",
    "ERROR-300": "필수 값이 누락되어 있습니다. 요청 인자를 확인해 주세요.",
    "ERROR-310": "해당하는 서비스를 찾을 수 없습니다. API 이름을 확인해 주세요.",
    "ERROR-333": "요청 위치 값은 정수여야 합니다.",
    "ERROR-336": "한 번에 요청할 수 있는 건수는 1,000건까지입니다.",
    "ERROR-337": "일별 트래픽 제한을 넘은 호출입니다. 다음 날 다시 시도해 주세요.",
    "ERROR-500": "서버 오류입니다. 잠시 뒤 다시 시도해 주세요.",
    "ERROR-600": "데이터베이스 연결 오류입니다. 잠시 뒤 다시 시도해 주세요.",
    "ERROR-601": "SQL 문장 오류입니다. 잠시 뒤 다시 시도해 주세요.",
}

#: 연도 검색 인자 — 네 자리 ASCII 숫자만 받는다.
YEAR_ARGS = frozenset({"ACNT_YR", "FSCL_YY", "OJ_YY"})
_YEAR = re.compile(r"[0-9]{4}")
_MONTH = re.compile(r"[0-9]{1,2}")

#: 수집하는 여섯 API의 이름.
REVENUE_STRUCTURE = "OPFI156"
NATIONAL_TAX_REVENUE = "OPFI157"
BUDGET_BY_PROGRAM = "ExpenditureBudgetInit5"
SPENDING_OF_PROGRAMS = "VWFOEM"
NATIONAL_DEBT = "GovernmentDebtYear"
STATE_PROPERTY = "NationalProperty"


@dataclass(frozen=True)
class ApiSpec:
    """열린재정 API 하나 — 재정데이터 이름과 검색 인자.

    `args`는 보낼 수 있는 검색 인자이고, `required`는 그 가운데 꼭 있어야 하는 것이다.
    """

    title: str
    args: tuple[str, ...]
    required: tuple[str, ...] = ()


#: 수집하는 API 목록 — 공식 상세 페이지의 Open API 탭에서 확인한 이름과 검색 인자다.
APIS: Mapping[str, ApiSpec] = {
    REVENUE_STRUCTURE: ApiSpec("재정수입구조(본예산총수입기준)", ("ACNT_YR",), ("ACNT_YR",)),
    NATIONAL_TAX_REVENUE: ApiSpec("국세수입추이", ("ACNT_YR",), ("ACNT_YR",)),
    BUDGET_BY_PROGRAM: ApiSpec(
        "세부사업 예산편성현황(총액)",
        (
            "FSCL_YY",
            "OFFC_NM",
            "FSCL_NM",
            "ACCT_NM",
            "FLD_NM",
            "SECT_NM",
            "PGM_NM",
            "ACTV_NM",
            "SACTV_NM",
            "BZ_CLS_NM",
        ),
        ("FSCL_YY",),
    ),
    SPENDING_OF_PROGRAMS: ApiSpec(
        "월별 지출집행상황", ("FSCL_YY", "EXE_M", "OFFC_CD", "FSCL_CD"), ("OFFC_CD",)
    ),
    NATIONAL_DEBT: ApiSpec("국가채무", ("OJ_YY",)),
    STATE_PROPERTY: ApiSpec("국유재산현황", ("OJ_YY",)),
}


class OpenFiscalClient:
    """열린재정 OpenAPI를 표준 라이브러리만으로 호출한다.

    키는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_OPENFISCAL_API_KEY` 환경 변수를 읽는다.
    키가 쿼리 `Key`로 들어가므로 오류의 글과 받은 행에서 키 값을 가린다.
    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """키를 정하고 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(api_key, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """키 값 대신 가린 표시만 보여 준다."""
        return f"OpenFiscalClient(api_key={self._api_key.masked()})"

    def rows(self, api_name: str, **args: str) -> list[dict[str, Any]]:
        """API 하나의 행을 쪽을 넘겨 가며 모두 읽는다.

        `args`는 그 API가 받는 검색 인자다. 응답의 칸 이름과 값은 받은 그대로 두고, 데이터가
        없으면(INFO-200) 빈 목록이다.
        """
        token, spec = _api_spec(api_name)
        checked = _checked_args(spec, args)
        return self._collect(token, checked)

    def _collect(self, api_name: str, args: Mapping[str, str]) -> list[dict[str, Any]]:
        """1쪽부터 받아 전체 건수만큼 모으고, 다 받았으면 더 부르지 않는다.

        받을 쪽이 상한을 넘으면 `TooManyPagesError`를 내고, 알린 건수보다 적게 받았으면
        `ApiError`를 낸다.
        """
        rows: list[dict[str, Any]] = []
        most: int | None = None
        page = 1
        while True:
            chunk, total = self._fetch(api_name, args, page)
            rows.extend(chunk)
            if total is not None:
                most = total if most is None else max(most, total)
            if not chunk:
                break
            if total is not None:
                if page * ROWS_PER_REQUEST >= total:
                    break
            elif len(chunk) < ROWS_PER_REQUEST:
                break
            next_page = page + 1
            last_page = None if total is None else pages_for(total, ROWS_PER_REQUEST)
            check_page_limit(SERVICE, next_page, last_page)
            page = next_page
        check_row_count(SERVICE, len(rows), most)
        return rows

    def _fetch(
        self, api_name: str, args: Mapping[str, str], page: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        """한 쪽을 받아 (행 목록, 전체 건수)를 돌려준다.

        응답에 요청 주소가 되돌아올 수 있으므로 오류의 글과 받은 행에서 키를 가린다.
        """
        with masked_errors(self._api_key.secret):
            url = self._url(api_name, args, page)
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            rows, total = _rows_from_body(api_name, body, status)
        return mask_secret_in_rows(rows, self._api_key.secret), total

    def _url(self, api_name: str, args: Mapping[str, str], page: int) -> str:
        """키·형식·쪽 인자와 검색 인자를 붙인 요청 주소를 만든다."""
        query = {
            KEY_PARAM: self._api_key.secret,
            TYPE_PARAM: JSON_TYPE,
            PAGE_PARAM: str(page),
            SIZE_PARAM: str(ROWS_PER_REQUEST),
            **args,
        }
        return f"{BASE_URL}/{api_name}?{urllib.parse.urlencode(query)}"


def collect_openfiscal(
    out_dir: Path,
    api_name: str,
    *,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
    **args: str,
) -> Path:
    """API 하나의 행을 `openfiscal_<API 이름>.csv`로 저장하고 그 경로를 돌려준다."""
    token, _spec = _api_spec(api_name)
    client = OpenFiscalClient(api_key, transport=transport, limiter=limiter)
    rows = client.rows(token, **args)
    return write_rows_csv(rows, Path(out_dir) / f"openfiscal_{token}.csv")


def _api_spec(api_name: str) -> tuple[str, ApiSpec]:
    """API 목록에 있는 이름인지 확인해 다듬은 이름과 명세를 돌려준다."""
    token = api_name.strip() if isinstance(api_name, str) else ""
    spec = APIS.get(token)
    if spec is None:
        raise ValueError(f"열린재정 API 목록에 없는 이름입니다. API: {', '.join(APIS)}")
    return token, spec


def _checked_args(spec: ApiSpec, args: Mapping[str, str]) -> dict[str, str]:
    """검색 인자가 그 API가 받는 것인지 확인하고 앞뒤 공백을 다듬는다."""
    if set(args) - set(spec.args):
        raise ValueError(
            f"이 API가 받지 않는 검색 인자가 있습니다. 검색 인자: {', '.join(spec.args)}"
        )
    checked: dict[str, str] = {}
    for name in spec.args:
        if name not in args:
            continue
        value = args[name]
        if not isinstance(value, str):
            raise ValueError(f"{name}는 문자열이어야 합니다.")
        token = value.strip()
        if not token:
            raise ValueError(f"{name}가 비어 있습니다.")
        if name in YEAR_ARGS and _YEAR.fullmatch(token) is None:
            raise ValueError(f"{name}는 4자리 숫자여야 합니다.")
        if name == "EXE_M":
            if _MONTH.fullmatch(token) is None or not 1 <= int(token) <= 12:
                raise ValueError("EXE_M은 1부터 12 사이의 월이어야 합니다.")
            token = token.zfill(2)
        checked[name] = token
    missing = [name for name in spec.required if name not in checked]
    if missing:
        raise ValueError(f"필요한 검색 인자가 없습니다: {', '.join(missing)}")
    return checked


def _rows_from_body(
    api_name: str, body: bytes, status: int
) -> tuple[list[dict[str, Any]], int | None]:
    """응답 본문을 (행 목록, 전체 건수)로 푼다. 오류 코드는 예외로 바꾼다."""
    payload = _decode_body(body)
    if status not in (HTTP_OK, HTTP_CREATED):
        raise _error_from(payload, api_name, status)
    if payload is None:
        raise _invalid(UNREADABLE_RESPONSE, status)
    return _rows_from_payload(payload, api_name, status)


def _decode_body(body: bytes) -> object | None:
    """본문을 UTF-8 JSON으로 푼다. JSON 글자를 문자열 하나로 더 감싼 응답도 푼다."""
    payload: object = decode_json(body.removeprefix(b"\xef\xbb\xbf"))
    for _ in range(2):
        if not isinstance(payload, str):
            break
        try:
            payload = decode_json(payload.strip().removeprefix("\ufeff").encode("utf-8"))
        except UnicodeEncodeError:
            return None
    return None if isinstance(payload, str) else payload


def _rows_from_payload(
    payload: object, api_name: str, status: int
) -> tuple[list[dict[str, Any]], int | None]:
    """응답 객체에서 (행 목록, 전체 건수)를 꺼낸다."""
    if not isinstance(payload, dict):
        raise _invalid("응답이 JSON 객체가 아닙니다.", status)
    result = _result_of(payload)
    if result is not None:
        return _rows_for_result(result, status)
    parts = _sections(payload, api_name)
    if not parts:
        raise _invalid("응답에 API 결과가 없습니다.", status)
    head = next((part["head"] for part in parts if "head" in part), None)
    row_value = next((part["row"] for part in parts if "row" in part), None)
    total, code, message = _head_fields(head)
    if code and code not in (CODE_OK, CODE_NO_DATA):
        raise _code_error(code, message, status)
    if total is not None and total < 0:
        raise _invalid("전체 건수가 음수입니다.", status)
    if code == CODE_NO_DATA:
        return [], total
    return _row_list(row_value, status), total


def _sections(payload: Mapping[str, Any], api_name: str) -> list[Mapping[str, Any]]:
    """API 이름 아래의 결과 묶음을 늘 목록으로 돌려준다."""
    section = payload.get(api_name)
    parts = section if isinstance(section, list) else [section]
    return [part for part in parts if isinstance(part, Mapping)]


def _head_fields(head: object) -> tuple[int | None, str, str]:
    """`head`에서 전체 건수와 결과 코드·메시지를 꺼낸다."""
    total: int | None = None
    code = ""
    message = ""
    items = head if isinstance(head, list) else [head]
    for item in items:
        if not isinstance(item, dict):
            continue
        if total is None and "list_total_count" in item:
            total = read_int(item.get("list_total_count"))
        result = _result_of(item)
        if result is not None and not code:
            code = _text(result.get("CODE"))
            message = _text(result.get("MESSAGE"))
    return total, code, message


def _rows_for_result(
    result: Mapping[str, Any], status: int
) -> tuple[list[dict[str, Any]], int | None]:
    """`RESULT`만 담긴 응답을 살핀다. 데이터 없음은 빈 목록, 나머지 오류는 예외로 올린다."""
    code = _text(result.get("CODE"))
    if not code:
        raise _invalid("응답에 결과 코드가 없습니다.", status)
    if code in (CODE_OK, CODE_NO_DATA):
        return [], None
    raise _code_error(code, _text(result.get("MESSAGE")), status)


def _row_list(value: object, status: int) -> list[dict[str, Any]]:
    """`row` 값을 행 목록으로 꺼낸다. 객체 하나면 한 행으로 본다."""
    if value is None:
        return []
    if isinstance(value, dict):
        rows_value: object = [value] if value else []
    else:
        rows_value = value
    if not isinstance(rows_value, list):
        raise _invalid("행이 목록이 아닙니다.", status)
    rows: list[dict[str, Any]] = []
    for item in rows_value:
        if not isinstance(item, dict):
            raise _invalid("행 목록에 객체가 아닌 값이 있습니다.", status)
        rows.append({str(key): item_value for key, item_value in item.items()})
    return rows


def _result_of(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """`RESULT`를 꺼낸다. 객체 하나를 담은 목록으로 와도 같은 객체로 본다."""
    result = payload.get("RESULT")
    if isinstance(result, list) and len(result) == 1:
        result = result[0]
    return result if isinstance(result, dict) else None


def _error_from(payload: object, api_name: str, status: int) -> ApiError:
    """HTTP 오류에서 본문의 결과 코드를 먼저 쓰고, 없으면 HTTP 상태로 오류를 만든다."""
    result = _error_result(payload, api_name)
    if result is not None:
        code = _text(result.get("CODE"))
        if code:
            return _code_error(code, _text(result.get("MESSAGE")), status)
    return ApiError(SERVICE, str(status), UNREADABLE_RESPONSE, status=status)


def _error_result(payload: object, api_name: str) -> Mapping[str, Any] | None:
    """오류 본문에서 `RESULT`를 찾는다 — 맨 위에 있거나 API 결과의 `head` 안에 있다."""
    if not isinstance(payload, dict):
        return None
    result = _result_of(payload)
    if result is not None:
        return result
    for part in _sections(payload, api_name):
        head = part.get("head")
        items = head if isinstance(head, list) else [head]
        for item in items:
            if isinstance(item, dict):
                found = _result_of(item)
                if found is not None:
                    return found
    return None


def _code_error(code: str, message: str, status: int) -> ApiError:
    """결과 코드로 오류를 만든다. 일별 한도(ERROR-337)는 `ApiLimitExceeded`."""
    text = message or MESSAGE_CODES.get(code, "")
    if code == CODE_LIMIT_EXCEEDED:
        return ApiLimitExceeded(SERVICE, code, text, status=status)
    return ApiError(SERVICE, code, text, status=status)


def _invalid(message: str, status: int) -> ApiError:
    """정해진 모양이 아닌 응답에 대한 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, message, status=status)


def _text(value: object) -> str:
    """JSON 값을 다듬은 문자열로 바꾼다. 문자열이 아니면 빈 문자열."""
    if isinstance(value, str):
        return value.strip()
    return ""
