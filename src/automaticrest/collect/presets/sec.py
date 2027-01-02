"""미국 SEC EDGAR 프리셋 — 기업 목록, 회사 정보, 공시 목록, 재무제표에서 뽑은 값(XBRL) 수집.

data.sec.gov의 공개 API를 쓰고, 기업 목록만 www.sec.gov에 있는 파일을 받는다. 키는 없지만, SEC는
요청의 User-Agent에 연락처를 밝히라고 한다.
"""

from __future__ import annotations

import datetime
import json
import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    USER_AGENT,
    ApiError,
    ApiKey,
    ApiLimitExceeded,
    HeaderTransport,
    RateLimiter,
    check_page_limit,
    header_transport,
    mask_secret_in_rows,
    masked_errors,
    resolve_api_key,
    write_rows_csv,
)

SERVICE = "sec"
BASE_URL = "https://data.sec.gov"
#: 기업 목록이 있는 호스트. 연결 하나로는 호스트 하나에만 보내므로 따로 켜는 연결이다.
WWW_SERVICE = "sec_www"
WWW_URL = "https://www.sec.gov"
CONTACT_ENV_VAR = "AUTOMATICREST_SEC_CONTACT"
#: 오류 글과 화면에서 연락처를 부르는 이름.
CONTACT_LABEL = "연락처"

#: 해마다, 분기마다 내는 보고서의 서식. 20-F와 40-F는 외국 회사가 낸다.
PERIODIC_FORMS = ("10-K", "10-KT", "10-Q", "10-QT", "20-F", "40-F")

COMPANIES_FILE = "sec_companies.csv"
FILINGS_FILE = "sec_filings.csv"
FACTS_FILE = "sec_facts.csv"

HTTP_OK = 200
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
LIMIT_STATUS = 429
#: 응답을 해석할 수 없거나 정해진 모양이 아닐 때의 오류 코드.
INVALID_RESPONSE = "invalid-response"
#: 그 주소에 데이터가 없다는 404 응답의 본문에 있는 글.
_NO_DATA = b"<Code>NoSuchKey</Code>"
_UNREADABLE_RESPONSE = "응답을 해석하지 못했습니다."
_REFUSED = (
    "요청을 거절했습니다. 연락처가 맞는지 확인하고, 요청이 너무 잦았다면 10분 뒤에 다시 해 보세요."
)

#: 이메일의 모양. 요청 헤더에 그대로 실으므로 ASCII 글자만 받는다.
_EMAIL = re.compile(r"[!-?A-~]+@[!-?A-~]+\.[!-?A-~]+", re.ASCII)
_CIK = re.compile(r"\d{1,10}", re.ASCII)
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", re.ASCII)
_INDEX_NAME = re.compile(r"[A-Za-z0-9._-]+\Z", re.ASCII)
#: 항목 — `us-gaap/Assets`처럼 분류 체계와 이름.
_CONCEPT = re.compile(r"[a-z][a-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._-]*", re.ASCII)
#: 단위 — `USD`, `USD/shares`. 주소에서 쓰는 `USD-per-shares`도 받는다.
_UNIT = re.compile(r"\w+(?:(?:/|-per-)\w+)?", re.ASCII)
#: 기간 — 한 해 `CY2023`, 한 분기 `CY2023Q1`, 분기의 마지막 날 `CY2023Q1I`.
_PERIOD = re.compile(r"CY\d{4}(?:Q[1-4]I?)?", re.ASCII)
#: 종목 기호가 있는 회사의 목록.
_TICKERS_PATH = "/files/company_tickers_exchange.json"
#: 오래된 공시를 나누어 담은 파일의 이름.
_OLDER_FILE = re.compile(r"CIK\d{10}-submissions-\d+\.json", re.ASCII)


class SecClient:
    """SEC의 EDGAR 데이터 API를 표준 라이브러리만으로 호출한다.

    연락처(이메일)는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_SEC_CONTACT` 환경 변수를
    읽어 요청마다 User-Agent에 싣는다. 회사는 CIK(SEC가 회사와 사람에게 붙이는 번호)로 찾고,
    행의 `cik`는 늘 앞을 0으로 채운 10자리다. `transport`와 `limiter`는 테스트가 가짜 구현으로
    바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        contact: str | None = None,
        *,
        transport: HeaderTransport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 60.0,
    ) -> None:
        """연락처를 확인하고 전송·간격 제한 도구를 준비한다."""
        self._contact = _check_contact(resolve_api_key(contact, CONTACT_ENV_VAR, CONTACT_LABEL))
        self._transport: HeaderTransport = header_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = _check_timeout(timeout)

    def __repr__(self) -> str:
        """연락처는 보여 주지 않는다."""
        return "SecClient()"

    def tickers(self) -> list[dict[str, Any]]:
        """종목 기호가 있는 회사의 CIK, 이름, 종목 기호, 거래소를 모두 읽는다.

        종목 기호마다 한 행이라 한 회사가 여러 번 나올 수 있다. SEC는 이 목록을 때때로 고치며,
        범위와 정확성은 보장하지 않는다. www.sec.gov로 보내므로 다른 메서드와 출구가 다르다.
        """
        payload = _object(self._get(_TICKERS_PATH, WWW_URL))
        names, rows = payload.get("fields"), payload.get("data")
        if not isinstance(names, list) or not isinstance(rows, list) or "cik" not in names:
            raise _invalid()
        if not all(isinstance(row, list) and len(row) == len(names) for row in rows):
            raise _invalid("기업 목록의 행마다 값의 수가 다릅니다.")
        found = [dict(zip(names, row, strict=True)) for row in rows]
        return self._masked([{**row, "cik": _padded(row["cik"])} for row in found])

    def company(self, cik: str) -> dict[str, Any]:
        """회사나 사람 하나의 이름, 종목 기호, 업종, 주소를 읽는다. 없는 CIK면 빈 사전이다."""
        code = cik_code(cik)
        payload = self._get(_submissions_path(code))
        if payload is None:
            return {}
        row: dict[str, Any] = {}
        for name, value in payload.items():
            if name != "filings":
                _add_cells(row, name, value)
        row["cik"] = code
        return self._masked([row])[0]

    def filings(
        self,
        cik: str,
        *,
        forms: str | Iterable[str] | None = None,
        amendments: bool = False,
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        """회사 하나의 공시 목록을 최근 것부터 읽는다. 없는 CIK면 빈 목록이다.

        `forms`는 남길 서식(`10-K` 등)이고, 하나를 글자로 주거나 목록으로 줄 수 있다. `start`와
        `end`는 제출한 날(`YYYY-MM-DD`)이다. API에는 거르는 조건이 없어 받은 뒤에 거르지만, 기간
        밖의 오래된 파일은 받지 않는다. `amendments`를 켜면 각 서식의 `/A` 수정 보고서도 함께
        남긴다.
        """
        return self.named_filings(cik, forms=forms, amendments=amendments, start=start, end=end)[1]

    def named_filings(
        self,
        cik: str,
        *,
        forms: str | Iterable[str] | None = None,
        amendments: bool = False,
        start: str | None = None,
        end: str | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """회사의 이름과 공시 목록. 둘은 한 응답에 함께 온다. 인자는 `filings`와 같다."""
        code = cik_code(cik)
        if forms is None:
            wanted = None
        else:
            wanted = set()
            for form in _form_list(forms):
                checked = _check_form(form)
                wanted.add(checked)
                if amendments:
                    wanted.add(f"{checked}/A")
        first, last = _check_dates(start, end)
        payload = self._get(_submissions_path(code))
        if payload is None:
            return "", []
        listed = _object(payload.get("filings"))
        rows = _filing_rows(_object(listed.get("recent")))
        names = _older_files(listed.get("files"), first, last)
        check_page_limit(SERVICE, 1, len(names))
        for name in names:
            older = self._get(f"/submissions/{name}")
            if older is None:
                raise _invalid("목록에 있는 파일이 없습니다.")
            rows.extend(_filing_rows(older))
        (company,) = self._masked([{"name": str(payload.get("name") or "")}])
        return company["name"], self._masked(
            [
                {"cik": code, **row}
                for row in rows
                if (wanted is None or row.get("form") in wanted)
                and first <= str(row.get("filingDate")) <= last
            ]
        )

    def xbrl_files(self, cik: str, accession: str) -> dict[str, bytes]:
        """한 공시의 값 XML과 이름 XML을 받는다. 값 파일이 없으면 빈 사전이다."""
        folder = _archive_folder(cik, accession)
        raw_index = self._get(f"{folder}/index.json", WWW_URL)
        if raw_index is None:
            return {}
        payload = _object(raw_index)
        directory = _object(payload.get("directory"))
        names = [
            item["name"]
            for item in _objects(directory.get("item", []))
            if isinstance(item.get("name"), str)
            and _INDEX_NAME.fullmatch(item["name"]) is not None
            and not item["name"].startswith(".")
        ]
        values = [name for name in names if name.endswith("_htm.xml")]
        if len(values) > 1:
            raise _invalid("값 파일이 하나가 아닙니다.")
        labels = [name for name in names if name.endswith("_lab.xml")]
        if len(labels) > 1:
            raise _invalid("이름 파일이 하나가 아닙니다.")
        if labels:
            definitions = labels
        else:
            definitions = [name for name in names if name.endswith(".xsd")]
            if len(definitions) != 1:
                if values:
                    raise _invalid("이름 파일이 없습니다.")
                return {}
        if not values:
            values = _paired_values(names, definitions[0])
            if not values:
                return {}
        value_bytes = self._get_bytes(f"{folder}/{values[0]}", WWW_URL)
        if value_bytes is None:
            raise _invalid("목록에 있는 파일이 없습니다.")
        label_bytes = self._get_bytes(f"{folder}/{definitions[0]}", WWW_URL)
        if label_bytes is None:
            raise _invalid("목록에 있는 파일이 없습니다.")
        return {values[0]: value_bytes, definitions[0]: label_bytes}

    def facts(self, cik: str, concept: str | None = None) -> list[dict[str, Any]]:
        """회사 하나가 공시한 값을 읽는다. `concept`을 주면 그 항목만 받는다. 없으면 빈 목록이다.

        같은 기간의 값이 여러 공시에 나오면 모두 온다. `frame`이 있으면 그 기간에 마지막으로
        제출한 값이고, 아홉 달 누적처럼 한 해나 한 분기가 아닌 기간에는 `frame`이 없다. 항목마다
        되풀이되는 긴 설명(`description`)은 넣지 않는다.
        """
        code = cik_code(cik)
        if concept is None:
            payload = self._get(f"/api/xbrl/companyfacts/CIK{code}.json")
        else:
            payload = self._get(
                f"/api/xbrl/companyconcept/CIK{code}/{_check_concept(concept)}.json"
            )
        if payload is None:
            return []
        rows: list[dict[str, Any]] = []
        for taxonomy, tag, body in _concepts(payload):
            shared = {
                "cik": code,
                "entityName": payload.get("entityName"),
                "taxonomy": taxonomy,
                "tag": tag,
                "label": body.get("label"),
            }
            for unit, values in _object(body.get("units")).items():
                rows.extend({**shared, "unit": unit, **row} for row in _objects(values))
        return self._masked(rows)

    def frame(self, concept: str, period: str, unit: str = "USD") -> list[dict[str, Any]]:
        """한 항목의 한 기간 값을 모든 회사에서 하나씩 읽는다. 없으면 빈 목록이다."""
        name = _check_concept(concept)
        measure = _check_unit(unit).replace("/", "-per-")
        payload = self._get(f"/api/xbrl/frames/{name}/{measure}/{_check_period(period)}.json")
        if payload is None:
            return []
        shared = {
            "taxonomy": payload.get("taxonomy"),
            "tag": payload.get("tag"),
            "label": payload.get("label"),
            "unit": payload.get("uom"),
            "frame": payload.get("ccp"),
        }
        rows = _objects(payload.get("data"))
        return self._masked([{**shared, **row, "cik": _padded(row.get("cik"))} for row in rows])

    def _get(self, path: str, base_url: str = BASE_URL) -> dict[str, Any] | None:
        """간격을 지켜 요청하고 JSON 객체를 돌려준다. 그 주소에 데이터가 없으면 `None`이다."""
        body = self._get_bytes(path, base_url)
        return None if body is None else _object(_decode(body))

    def _get_bytes(self, path: str, base_url: str = BASE_URL) -> bytes | None:
        """간격을 지켜 요청하고 본문을 바꾸지 않고 돌려준다."""
        with masked_errors(self._contact.secret):
            self._limiter.wait()
            agent = {"User-Agent": f"{USER_AGENT} {self._contact.secret}"}
            status, body = self._transport(f"{base_url}{path}", self._timeout, agent)
            if status == HTTP_NOT_FOUND and _NO_DATA in body:
                return None
            if status != HTTP_OK:
                raise _status_error(status)
            return body

    def _masked(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """받은 행에 연락처가 있으면 가린다."""
        return mask_secret_in_rows(rows, self._contact.secret)


def collect_sec(
    out_dir: Path,
    ciks: str | Iterable[str],
    *,
    contact: str | None = None,
    transport: HeaderTransport | None = None,
    limiter: RateLimiter | None = None,
) -> list[Path]:
    """회사마다 회사 정보, 공시 목록, 공시한 값을 모아 `out_dir`에 CSV 세 개로 저장한다.

    만든 파일 경로를 `sec_companies.csv`, `sec_filings.csv`, `sec_facts.csv`의 차례로 돌려준다.
    """
    codes = list(dict.fromkeys(map(cik_code, [ciks] if isinstance(ciks, str) else ciks)))
    if not codes:
        raise ValueError("CIK 목록이 비어 있습니다.")
    client = SecClient(contact, transport=transport, limiter=limiter)
    companies = [client.company(code) for code in codes]
    filings = [row for code in codes for row in client.filings(code)]
    facts = [row for code in codes for row in client.facts(code)]
    folder = Path(out_dir)
    return [
        write_rows_csv([row for row in companies if row], folder / COMPANIES_FILE),
        write_rows_csv(filings, folder / FILINGS_FILE),
        write_rows_csv(facts, folder / FACTS_FILE),
    ]


def cik_code(cik: str) -> str:
    """CIK를 확인하고 앞을 0으로 채운 10자리로 바꾼다."""
    token = cik.strip() if isinstance(cik, str) else ""
    if _CIK.fullmatch(token) is None:
        raise ValueError("CIK는 1~10자리 숫자여야 합니다.")
    return token.zfill(10)


def archive_url(cik: str, accession: str, name: str) -> str:
    """공시 하나에 든 파일의 주소."""
    return f"{WWW_URL}{_archive_folder(cik, accession)}/{name}"


def _archive_folder(cik: str, accession: str) -> str:
    """공시 하나의 파일이 모여 있는 주소의 경로."""
    return f"/Archives/edgar/data/{int(cik_code(cik))}/{_accession_code(accession)}"


def _accession_code(accession: str) -> str:
    """접수번호를 확인하고 빼기 표시를 뗀다."""
    token = accession.strip() if isinstance(accession, str) else ""
    if _ACCESSION.fullmatch(token) is None:
        raise ValueError("접수번호가 올바르지 않습니다.")
    return token.replace("-", "")


def _check_contact(contact: ApiKey) -> ApiKey:
    """연락처가 이메일의 모양인지 확인한다. 오류의 글에 값을 담지 않는다."""
    if _EMAIL.fullmatch(contact.secret) is None:
        raise ValueError(f"{CONTACT_LABEL}는 me@example.com 같은 이메일이어야 합니다.")
    return contact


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


def _form_list(forms: str | Iterable[str]) -> list[str]:
    """서식 하나를 글자로 받으면 한 자리 목록으로 바꾼다."""
    if isinstance(forms, str):
        return [forms]
    if isinstance(forms, Iterable):
        return list(forms)
    raise ValueError("서식은 10-K처럼 글이거나 글자의 목록이어야 합니다.")


def _paired_values(names: list[str], definition: str) -> list[str]:
    """이름 파일과 줄기가 같은 값 XML. 인라인 XBRL이 아닌 공시에 쓴다."""
    base = definition.removesuffix("_lab.xml").removesuffix(".xsd")
    return [name for name in names if name == f"{base}.xml"]


def _check_form(form: str) -> str:
    """서식의 이름이 비어 있지 않은지 확인한다."""
    token = form.strip() if isinstance(form, str) else ""
    if not token:
        raise ValueError("서식은 10-K처럼 비어 있지 않은 글자여야 합니다.")
    return token


def _check_dates(start: str | None, end: str | None) -> tuple[str, str]:
    """제출한 날의 처음과 끝을 확인한다. 주지 않은 쪽은 모든 날이 들어가는 값으로 채운다."""
    first = "0000-00-00" if start is None else _check_date(start)
    last = "9999-99-99" if end is None else _check_date(end)
    if last < first:
        raise ValueError("end는 start보다 앞설 수 없습니다.")
    return first, last


def _check_date(value: str) -> str:
    """`YYYY-MM-DD` 모양이고 달력에 있는 날짜인지 확인한다."""
    token = value.strip() if isinstance(value, str) else ""
    try:
        if datetime.datetime.strptime(token, "%Y-%m-%d").strftime("%Y-%m-%d") == token:
            return token
    except ValueError:
        pass
    raise ValueError("날짜는 달력에 있는 YYYY-MM-DD여야 합니다.")


def _check_concept(concept: str) -> str:
    """항목이 `분류 체계/이름` 모양인지 확인한다."""
    token = concept.strip() if isinstance(concept, str) else ""
    if _CONCEPT.fullmatch(token) is None:
        raise ValueError("항목은 us-gaap/Assets 같은 모양이어야 합니다.")
    return token


def _check_unit(unit: str) -> str:
    """단위의 모양을 확인한다."""
    token = unit.strip() if isinstance(unit, str) else ""
    if _UNIT.fullmatch(token) is None:
        raise ValueError("단위는 USD나 USD/shares 같은 모양이어야 합니다.")
    return token


def _check_period(period: str) -> str:
    """기간의 모양을 확인한다."""
    token = period.strip() if isinstance(period, str) else ""
    if _PERIOD.fullmatch(token) is None:
        raise ValueError("기간은 CY2023, CY2023Q1, CY2023Q1I 같은 모양이어야 합니다.")
    return token


def _submissions_path(code: str) -> str:
    """회사 정보와 최근 공시가 함께 오는 주소의 경로."""
    return f"/submissions/CIK{code}.json"


def _status_error(status: int) -> ApiError:
    """HTTP 상태에 맞는 오류를 만든다. SEC의 오류 본문은 HTML이나 XML이라 옮기지 않는다."""
    if status == LIMIT_STATUS:
        return ApiLimitExceeded(SERVICE, str(status), _REFUSED, status=status)
    text = _REFUSED if status == HTTP_FORBIDDEN else _UNREADABLE_RESPONSE
    return ApiError(SERVICE, str(status), text, status=status)


def _invalid(message: str = _UNREADABLE_RESPONSE) -> ApiError:
    """정해진 모양이 아닌 응답에 대한 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, message, status=HTTP_OK)


def _decode(body: bytes) -> object:
    """본문을 JSON으로 푼다. `0.00001` 같은 실수는 받은 글자를 그대로 둔다."""
    try:
        parsed: object = json.loads(body, parse_float=str)
    except (ValueError, RecursionError):
        raise _invalid() from None
    return parsed


def _object(value: object) -> dict[str, Any]:
    """JSON 객체인지 확인한다."""
    if not isinstance(value, dict):
        raise _invalid()
    return value


def _objects(value: object) -> list[dict[str, Any]]:
    """JSON 객체의 목록인지 확인한다."""
    if not isinstance(value, list):
        raise _invalid()
    return [_object(item) for item in value]


def _padded(cik: object) -> str:
    """응답에 숫자로 오는 CIK를 10자리 글자로 바꾼다."""
    if isinstance(cik, bool) or not isinstance(cik, (int, str)):
        raise _invalid()
    token = str(cik).strip()
    if _CIK.fullmatch(token) is None:
        raise _invalid()
    return token.zfill(10)


def _older_files(value: object, first: str, last: str) -> list[str]:
    """오래된 공시를 담은 파일 가운데 기간과 겹치는 것의 이름. 받은 차례는 최근 것부터다."""
    names = []
    for item in _objects(value):
        name, begin, until = (item.get(key) for key in ("name", "filingFrom", "filingTo"))
        if not isinstance(name, str) or _OLDER_FILE.fullmatch(name) is None:
            raise _invalid()
        if str(begin) <= last and first <= str(until):
            names.append(name)
    return names


def _filing_rows(columns: Mapping[str, Any]) -> list[dict[str, Any]]:
    """칸마다 값의 목록으로 온 공시를 행으로 바꾼다. 목록의 길이가 다르면 받지 않는다."""
    values = list(columns.values())
    if not all(isinstance(value, list) and len(value) == len(values[0]) for value in values):
        raise _invalid("공시 목록의 칸마다 값의 수가 다릅니다.")
    return [dict(zip(columns, row, strict=True)) for row in zip(*values, strict=True)]


def _concepts(payload: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """응답에 있는 항목을 (분류 체계, 이름, 내용)으로 늘어놓는다. 항목 하나의 응답도 받는다."""
    if "tag" in payload:
        return [(str(payload.get("taxonomy")), str(payload["tag"]), payload)]
    return [
        (taxonomy, tag, _object(body))
        for taxonomy, tags in _object(payload.get("facts")).items()
        for tag, body in _object(tags).items()
    ]


def _add_cells(row: dict[str, Any], name: str, value: object) -> None:
    """값 하나를 칸으로 넣는다. 객체는 안쪽 이름을 붙여 펼치고, 목록은 한 칸에 담는다."""
    if isinstance(value, dict):
        for inner, item in value.items():
            _add_cells(row, f"{name}_{inner}", item)
    elif isinstance(value, list):
        row[name] = _list_cell(value)
    else:
        row[name] = value


def _list_cell(items: list[Any]) -> str:
    """글자의 목록은 `; `로 잇는다. 종목 기호와 거래소의 차례가 맞도록 빈 값의 자리도 남긴다."""
    if any(isinstance(item, (dict, list)) for item in items):
        return json.dumps(items, ensure_ascii=False)
    return "; ".join("" if item is None else str(item) for item in items)
