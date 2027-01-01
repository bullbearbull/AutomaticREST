"""일본 EDINET 프리셋 — 기업 목록, 날짜별 서류 목록, 서류에 든 재무제표의 값 수집.

금융청의 EDINET API v2를 쓴다. 기업 목록(EDINET 코드 목록)만 키 없이 받는 파일이고 호스트가 다르다.
"""

from __future__ import annotations

import csv
import datetime
import io
import math
import re
import unicodedata
import urllib.parse
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    DEFAULT_TIMEOUT,
    INVALID_RESPONSE,
    ApiError,
    ApiLimitExceeded,
    RateLimiter,
    Transport,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    read_int,
    read_limited,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)

SERVICE = "edinet"
BASE_URL = "https://api.edinet-fsa.go.jp/api/v2"
#: 기업 목록이 있는 호스트. 연결 하나로는 호스트 하나에만 보내므로 따로 켜는 연결이다.
CODES_SERVICE = "edinet_dl"
CODES_URL = "https://disclosure2dl.edinet-fsa.go.jp"
KEY_ENV_VAR = "AUTOMATICREST_EDINET_API_KEY"
KEY_PARAM = "Subscription-Key"

#: 한 번에 받을 수 있는 기간(일, 양 끝 포함).
MAX_DAYS = 366
#: ZIP 하나를 풀어 받아들이는 크기의 합.
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024

DOCUMENTS_FILE = "edinet_documents.csv"
VALUES_FILE = "edinet_values.csv"
CODES_FILE = "edinet_codes.csv"

HTTP_OK = 200
_BAD_REQUEST = 400
_UNAUTHORIZED = 401
_NOT_FOUND = 404
_TOO_MANY = 429

#: 서류 목록까지 받는 `type`. 1은 건수만 준다.
_LIST = "2"
#: 서류를 CSV로 바꾼 ZIP을 받는 `type`.
_CSV = "5"
_CODES_PATH = "/searchdocument/codelist/Edinetcode.zip"

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_DOC_ID = re.compile(r"[A-Z0-9]{8}", re.ASCII)

#: 기업 목록의 칸. 전각 영문과 괄호는 반각으로 바꿔서 찾는다. 서류 목록에도 있는 칸은 이름을 맞춘다.
_CODE_COLUMNS = {
    "EDINETコード": "edinetCode",
    "提出者種別": "filerType",
    "上場区分": "listed",
    "連結の有無": "consolidated",
    "資本金": "capital",
    "決算日": "fiscalYearEnd",
    "提出者名": "filerName",
    "提出者名(英字)": "filerNameEnglish",
    "提出者名(ヨミ)": "filerNameKana",
    "所在地": "address",
    "提出者業種": "industry",
    "証券コード": "secCode",
    "提出者法人番号": "JCN",
}
#: 서류를 바꾼 CSV의 칸.
_VALUE_COLUMNS = {
    "要素ID": "elementId",
    "項目名": "itemName",
    "コンテキストID": "contextId",
    "相対年度": "relativeYear",
    "連結・個別": "consolidated",
    "期間・時点": "periodOrInstant",
    "ユニットID": "unitId",
    "単位": "unit",
    "値": "value",
}
#: 오류 코드마다 덧붙이는 글.
_HELP = {
    _BAD_REQUEST: "서류 목록은 오늘까지, 10년이 지나지 않은 날만 받을 수 있습니다.",
    _UNAUTHORIZED: "API 키가 맞는지 확인하세요.",
}


class EdinetClient:
    """EDINET API v2를 표준 라이브러리만으로 호출한다.

    키는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_EDINET_API_KEY` 환경 변수를 읽는다.
    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """키를 정하고 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(api_key, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = _check_timeout(timeout)

    def __repr__(self) -> str:
        """키 값 대신 가린 표시만 보여 준다."""
        return f"EdinetClient(api_key={self._api_key.masked()})"

    def documents(
        self,
        date: str,
        *,
        edinet_codes: str | Iterable[str] | None = None,
        doc_types: str | Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        """하루에 올라온 서류의 목록을 읽는다. 날짜는 일본 시간으로 `2024-06-20`처럼 준다.

        `edinet_codes`(낸 회사)와 `doc_types`(서류 종류)를 주면 받은 목록에서 그것만 고른다.
        글 하나로도 줄 수 있고, 그럴 때는 글자를 쪼개지 않는다.
        행은 `date`와 `seqNumber`로 구분한다. 취하됐거나 열람 기간이 끝난 서류는 번호만 남고
        다른 칸이 비어 있어서, 골라 받으면 나오지 않는다.
        """
        day = _check_date(date).isoformat()
        wanted = {"edinetCode": edinet_codes, "docTypeCode": doc_types}
        chosen = {
            name: {_code_key(name, value) for value in _filter_list(values)}
            for name, values in wanted.items()
            if values is not None
        }
        with masked_errors(self._api_key.secret):
            status, body = self._get("documents.json", {"date": day, "type": _LIST})
            payload = decode_json_object(body)
            code = _status_code(payload)
            if status != HTTP_OK or payload is None or code != HTTP_OK:
                raise _error(payload, status)
            rows = payload.get("results")
            count = _result_count(payload)
            if rows is None and count == 0:
                rows = []
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise _invalid(SERVICE, "응답에 서류 목록이 없습니다.")
            if count is not None and count != len(rows):
                raise _invalid(SERVICE, "응답의 서류 건수가 목록과 맞지 않습니다.")
        found = [
            {"date": day, **row}
            for row in rows
            if all(_code_key(name, row.get(name)) in values for name, values in chosen.items())
        ]
        return mask_secret_in_rows(found, self._api_key.secret)

    def values(
        self, doc_id: str, elements: str | Iterable[str] | None = None
    ) -> list[dict[str, Any]]:
        """서류 하나에 든 값(XBRL을 CSV로 바꾼 것)을 읽는다. `elements`를 주면 그 항목만 고른다.

        글 하나로도 줄 수 있고, 그럴 때는 글자를 쪼개지 않는다.
        서류 목록의 `csvFlag`가 1인 서류에만 있다. 값이 없는 서류, 없는 번호, 열람 기간이 끝난
        서류는 구분되지 않고 모두 빈 목록이다. 글로 된 값은 EDINET이 30,000자에서 자른다.
        """
        number = check_doc_id(doc_id)
        chosen = None if elements is None else set(_filter_list(elements))
        with masked_errors(self._api_key.secret):
            status, body = self._get(f"documents/{number}", {"type": _CSV})
            if status != HTTP_OK or not _looks_like_zip(body):
                if status == HTTP_OK and _looks_like_pdf(body):
                    return []
                payload = decode_json_object(body)
                if _status_code(payload) == _NOT_FOUND:
                    return []
                raise _error(payload, status)
            rows = [
                {"docID": number, "fileName": name, **row}
                for name, content in _csv_files(SERVICE, body)
                for row in _value_rows(content)
                if chosen is None or row["elementId"] in chosen
            ]
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _get(self, endpoint: str, params: Mapping[str, str]) -> tuple[int, bytes]:
        """키를 붙인 주소로 GET을 보낸다(호출 사이 최소 간격 적용)."""
        query = urllib.parse.urlencode({**params, KEY_PARAM: self._api_key.secret})
        self._limiter.wait()
        return self._transport(f"{BASE_URL}/{endpoint}?{query}", self._timeout)


def code_list(
    *,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, str]]:
    """EDINET에 서류를 내는 회사와 사람의 목록을 모두 읽는다. 키는 필요 없다.

    `listed`가 `上場`이면 상장사다. 상장하지 않은 회사, 펀드, 주식을 많이 가진 개인도 들어 있다.
    """
    send: Transport = urllib_transport if transport is None else transport
    seconds = _check_timeout(timeout)
    (RateLimiter() if limiter is None else limiter).wait()
    status, body = send(f"{CODES_URL}{_CODES_PATH}", seconds)
    if status != HTTP_OK:
        raise ApiError(CODES_SERVICE, str(status), "기업 목록을 받지 못했습니다.", status=status)
    if not _looks_like_zip(body):
        raise _invalid(CODES_SERVICE, "기업 목록이 ZIP이 아닙니다. 점검 중일 수 있습니다.")
    return [
        row for _name, content in _csv_files(CODES_SERVICE, body) for row in _code_rows(content)
    ]


def collect_edinet(
    out_dir: Path,
    start: str,
    end: str | None = None,
    *,
    edinet_codes: str | Iterable[str] | None = None,
    doc_types: str | Iterable[str] | None = None,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> list[Path]:
    """기간의 서류 목록과 그 서류에 든 값을 모아 `out_dir`에 CSV 두 개로 저장한다.

    만든 파일 경로를 `edinet_documents.csv`, `edinet_values.csv`의 차례로 돌려준다. 값은 서류마다
    한 번씩 더 요청해서 받으므로 회사나 서류 종류를 좁혀서 쓴다.
    """
    dates = days(start, end)
    codes = None if edinet_codes is None else _filter_list(edinet_codes)
    types = None if doc_types is None else _filter_list(doc_types)
    client = EdinetClient(api_key, transport=transport, limiter=limiter)
    documents = [
        row for day in dates for row in client.documents(day, edinet_codes=codes, doc_types=types)
    ]
    with_values = dict.fromkeys(row["docID"] for row in documents if row.get("csvFlag") == "1")
    values = [row for doc_id in with_values for row in client.values(doc_id)]
    folder = Path(out_dir)
    return [
        write_rows_csv(documents, folder / DOCUMENTS_FILE),
        write_rows_csv(values, folder / VALUES_FILE),
    ]


def collect_edinet_codes(
    out_dir: Path,
    *,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """기업 목록을 `out_dir`의 `edinet_codes.csv`에 저장하고 경로를 돌려준다."""
    rows = code_list(transport=transport, limiter=limiter)
    return write_rows_csv(rows, Path(out_dir) / CODES_FILE)


def days(start: str, end: str | None = None) -> list[str]:
    """기간의 모든 날. 주말과 공휴일에도 목록이 있어 빼지 않는다. `end`가 없으면 하루다."""
    first = _check_date(start)
    last = first if end is None else _check_date(end)
    if last < first:
        raise ValueError("end는 start보다 앞설 수 없습니다.")
    total = (last - first).days + 1
    if total > MAX_DAYS:
        raise ValueError(f"기간은 최대 {MAX_DAYS}일까지 받을 수 있습니다.")
    return [(first + datetime.timedelta(days=offset)).isoformat() for offset in range(total)]


def _check_timeout(value: object) -> float:
    """`timeout`이 0보다 큰 유한한 숫자인지 확인해 실수로 돌려준다."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("timeout은 0보다 큰 유한한 숫자여야 합니다.")
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError("timeout은 0보다 큰 유한한 숫자여야 합니다.") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout은 0보다 큰 유한한 숫자여야 합니다.")
    return seconds


def check_doc_id(doc_id: str) -> str:
    """서류 번호가 영문 대문자와 숫자 8자리인지 확인한다."""
    token = doc_id.strip() if isinstance(doc_id, str) else ""
    if _DOC_ID.fullmatch(token) is None:
        raise ValueError("서류 번호는 S100ABCD처럼 영문 대문자와 숫자 8자리여야 합니다.")
    return token


def _check_date(value: str) -> datetime.date:
    """`2024-06-20` 모양의 날짜를 확인한다."""
    token = value.strip() if isinstance(value, str) else ""
    if _DATE.fullmatch(token) is None:
        raise ValueError("날짜는 2024-06-20처럼 적어야 합니다.")
    try:
        return datetime.date.fromisoformat(token)
    except ValueError:
        raise ValueError("달력에 없는 날짜입니다.") from None


def _status_code(payload: Mapping[str, Any] | None) -> int | None:
    """응답 안의 상태 코드. EDINET은 오류도 HTTP 200으로 보내고 코드를 본문에 적는다."""
    if payload is None:
        return None
    # 키나 한도의 오류는 모양이 다르다. 대소문자가 다른 statusCode도 함께 읽는다.
    if "StatusCode" in payload:
        return read_int(payload["StatusCode"])
    if "statusCode" in payload:
        return read_int(payload["statusCode"])
    metadata = payload.get("metadata")
    return read_int(metadata.get("status")) if isinstance(metadata, dict) else None


def _result_count(payload: Mapping[str, Any]) -> int | None:
    """응답이 알려 준 서류 건수. 적혀 있지 않으면 `None`이다."""
    metadata = payload.get("metadata")
    resultset = metadata.get("resultset") if isinstance(metadata, dict) else None
    given = resultset.get("count") if isinstance(resultset, dict) else None
    if given is None:
        return None
    count = read_int(given)
    if count is None or count < 0:
        raise _invalid(SERVICE, "응답의 서류 건수를 읽을 수 없습니다.")
    return count


def _error(payload: Mapping[str, Any] | None, http_status: int) -> ApiError:
    """오류 응답으로 오류를 만든다. 429는 `ApiLimitExceeded`."""
    code = _status_code(payload)
    if payload is None or code is None or code == HTTP_OK:
        code_text = INVALID_RESPONSE if http_status == HTTP_OK else str(http_status)
        text = "응답을 해석하지 못했습니다. EDINET이 점검 중일 수 있습니다."
        return ApiError(SERVICE, code_text, text, status=http_status)
    metadata = payload.get("metadata")
    source = metadata if isinstance(metadata, dict) else payload
    message = source.get("message")
    parts = [message.strip() if isinstance(message, str) else "", _HELP.get(code, "")]
    kind = ApiLimitExceeded if code == _TOO_MANY else ApiError
    return kind(SERVICE, str(code), " ".join(filter(None, parts)), status=http_status)


def _invalid(service: str, text: str) -> ApiError:
    """응답이 정해진 모양이 아닐 때의 오류."""
    return ApiError(service, INVALID_RESPONSE, text, status=HTTP_OK)


def _filter_list(given: str | Iterable[str]) -> list[str]:
    """고름값을 목록으로 바꾼다. 글 하나는 목록 하나로 보고 글을 글자로 쪼개지 않는다.

    글도 글의 목록도 아니면 보내기 전에 `ValueError`를 낸다.
    """
    if isinstance(given, str):
        return [given.strip()]
    if not isinstance(given, Iterable):
        raise ValueError("고름값은 글 하나이거나 글의 목록이어야 합니다.")
    items = list(given)
    if not all(isinstance(item, str) for item in items):
        raise ValueError("고름값은 글 하나이거나 글의 목록이어야 합니다.")
    return [item.strip() for item in items]


def _code_key(name: str, value: object) -> str | None:
    """고름값과 행의 코드를 견줄 모양으로 바꾼다. 앞의 0과 전각·대소문자는 가리지 않는다."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if name == "edinetCode":
        text = text.upper()
        if text.startswith("E") and text[1:].isascii() and text[1:].isdigit():
            return f"E{text[1:].lstrip('0').zfill(5)}"
        return text
    if text.isascii() and text.isdigit():
        return text.lstrip("0") or "0"
    return text


def _looks_like_zip(body: bytes) -> bool:
    """ZIP 파일 시그니처(`PK`)로 시작하는지 본다."""
    return body.startswith(b"PK")


def _looks_like_pdf(body: bytes) -> bool:
    """PDF 파일 시그니처(`%PDF`)로 시작하는지 본다."""
    return body.startswith(b"%PDF")


def _csv_files(service: str, body: bytes) -> Iterator[tuple[str, bytes]]:
    """ZIP 안의 CSV마다 (폴더를 뺀 이름, 내용)을 준다. 푼 크기의 합에 상한이 있다."""
    left = MAX_UNZIPPED_BYTES
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            # 이름이 겹치는 항목도 각각 읽는다. 이름으로 찾으면 마지막 것만 두 번 읽힌다.
            entries = [
                entry
                for entry in archive.infolist()
                if not entry.is_dir() and entry.filename.lower().endswith(".csv")
            ]
            if not entries:
                raise _invalid(service, "ZIP 안에 CSV 파일이 없습니다.")
            for entry in entries:
                with archive.open(entry) as handle:
                    content = read_limited(handle, left)
                left -= len(content)
                yield entry.filename.replace("\\", "/").rsplit("/", 1)[-1], content
    except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError):
        raise _invalid(service, "ZIP을 열 수 없습니다.") from None


def _value_rows(content: bytes) -> list[dict[str, str]]:
    """서류를 바꾼 CSV(탭으로 나눈 UTF-16LE)를 행으로 읽는다."""
    table = _table(SERVICE, content, "utf-16-le", "\t")
    return _named_rows(SERVICE, table, _VALUE_COLUMNS, "要素ID")


def _code_rows(content: bytes) -> list[dict[str, str]]:
    """기업 목록 CSV를 행으로 읽는다. 첫 줄은 받은 날과 건수라 건너뛴다."""
    table = _table(CODES_SERVICE, content, "cp932", ",")
    return _named_rows(CODES_SERVICE, table[1:], _CODE_COLUMNS, "EDINETコード")


def _table(service: str, content: bytes, encoding: str, delimiter: str) -> list[list[str]]:
    """CSV를 칸의 목록으로 푼다. 빈 줄은 뺀다."""
    try:
        text = content.decode(encoding).removeprefix("\ufeff")
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        return [cells for cells in reader if any(cell.strip() for cell in cells)]
    except (UnicodeDecodeError, csv.Error):
        raise _invalid(service, "CSV를 해석하지 못했습니다.") from None


def _named_rows(
    service: str, table: list[list[str]], columns: Mapping[str, str], needed: str
) -> list[dict[str, str]]:
    """첫 줄을 칸 이름으로 삼아 행을 만든다. 이름을 모르는 칸은 받은 이름 그대로 둔다."""
    received = table[0] if table else []
    header = [unicodedata.normalize("NFKC", name) for name in received]
    if needed not in header or any(len(cells) != len(received) for cells in table):
        raise _invalid(service, "CSV의 칸이 알려진 모양과 다릅니다.")
    names = [columns.get(name, original) for name, original in zip(header, received, strict=True)]
    return [dict(zip(names, cells, strict=True)) for cells in table[1:]]
