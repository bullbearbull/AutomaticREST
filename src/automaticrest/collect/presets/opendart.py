"""OpenDART 프리셋 — 고유번호·기업개황·공시검색·전체 재무제표 수집."""

from __future__ import annotations

import calendar
import io
import re
import urllib.parse
import xml.etree.ElementTree as ElementTree
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from automaticrest.collect.client import (
    ApiError,
    ApiLimitExceeded,
    DtdDeclarationError,
    RateLimiter,
    Transport,
    check_page_echo,
    check_page_limit,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    read_int,
    read_limited,
    reject_dtd_declarations,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)

SERVICE = "opendart"
BASE_URL = "https://opendart.fss.or.kr/api"
KEY_ENV_VAR = "AUTOMATICREST_OPENDART_API_KEY"
KEY_PARAM = "crtfc_key"

HTTP_OK = 200
STATUS_OK = "000"
STATUS_NO_DATA = "013"
STATUS_NO_FILE = "014"
STATUS_LIMIT_EXCEEDED = "020"
#: 받은 ZIP이 온전하지 않을 때의 오류 코드.
INVALID_ZIP = "invalid-zip"

#: 공시검색 한 페이지 최대 건수(문서: `page_count` 1~100).
MAX_PAGE_COUNT = 100
#: 고유번호 ZIP을 풀어 받아들이는 XML 크기 상한.
MAX_CORP_CODE_XML_BYTES = 100 * 1024 * 1024
DEFAULT_REPORT_CODE = "11011"

#: 정기보고서 코드(문서: `fnlttSinglAcntAll.json`의 `reprt_code`).
REPORT_CODES: dict[str, str] = {
    "11013": "1분기보고서",
    "11012": "반기보고서",
    "11014": "3분기보고서",
    "11011": "사업보고서",
}
#: `fs_div` 값(문서: OFS 개별, CFS 연결).
FS_DIVISIONS = ("CFS", "OFS")
#: `fnlttSinglIndx`의 지표분류코드(문서: 수익성·안정성·성장성·활동성).
INDEX_CODES: dict[str, str] = {
    "M210000": "수익성지표",
    "M220000": "안정성지표",
    "M230000": "성장성지표",
    "M240000": "활동성지표",
}
#: 정기보고서의 종류. 공시 목록의 보고서명에 이대로 나온다.
PERIODIC_REPORTS = ("사업보고서", "반기보고서", "분기보고서")
#: XBRL 표준 계정의 재무제표 구분. 이름이 같은 것은 연결과 개별, 표시 방법이 다르다.
TAXONOMY_STATEMENTS: dict[str, str] = {
    **{f"BS{number}": "재무상태표" for number in range(1, 5)},
    **{f"IS{number}": "별개의 손익계산서" for number in range(1, 5)},
    **{f"CIS{number}": "포괄손익계산서" for number in range(1, 5)},
    **{f"DCIS{number}": "단일 포괄손익계산서" for number in range(1, 9)},
    **{f"CF{number}": "현금흐름표" for number in range(1, 5)},
    **{f"SCE{number}": "자본변동표" for number in range(1, 3)},
}

#: 개발 가이드(공시정보·재무정보 상세)의 공통 상태 코드 표.
STATUS_CODES: dict[str, str] = {
    "000": "정상",
    "010": "등록되지 않은 키입니다.",
    "011": "사용할 수 없는 키입니다.",
    "012": "접근할 수 없는 IP입니다.",
    "013": "조회된 데이타가 없습니다.",
    "014": "파일이 존재하지 않습니다.",
    "020": "요청 제한을 초과하였습니다.",
    "021": "조회 가능한 회사 개수가 초과하였습니다.(최대 100건)",
    "100": "필드의 부적절한 값입니다.",
    "101": "부적절한 접근입니다.",
    "800": "시스템 점검으로 인한 서비스가 중지 중입니다.",
    "900": "정의되지 않은 오류가 발생하였습니다.",
    "901": "사용자 계정의 개인정보 보유기간이 만료되어 사용할 수 없는 키입니다.",
}


@dataclass(frozen=True)
class ReportApi:
    """목록 응답을 주는 OpenDART 보고서 API 하나 — 한글 제목과 요청 인자 종류."""

    title: str
    kind: str


#: 목록 응답을 주는 OpenDART 보고서 API 68가지(주소 이름 → 제목·인자 종류).
#: kind: year=사업연도·보고서, index=사업연도·보고서·지표분류, company=고유번호, period=기간.
REPORT_APIS: dict[str, ReportApi] = {
    "stockTotqySttus": ReportApi("주식의 총수 현황", "year"),
    "tesstkAcqsDspsSttus": ReportApi("자기주식 취득 및 처분 현황", "year"),
    "alotMatter": ReportApi("배당에 관한 사항", "year"),
    "irdsSttus": ReportApi("증자(감자) 현황", "year"),
    "detScritsIsuAcmslt": ReportApi("채무증권 발행실적", "year"),
    "entrprsBilScritsNrdmpBlce": ReportApi("기업어음증권 미상환 잔액", "year"),
    "srtpdPsndbtNrdmpBlce": ReportApi("단기사채 미상환 잔액", "year"),
    "cprndNrdmpBlce": ReportApi("회사채 미상환 잔액", "year"),
    "newCaplScritsNrdmpBlce": ReportApi("신종자본증권 미상환 잔액", "year"),
    "cndlCaplScritsNrdmpBlce": ReportApi("조건부 자본증권 미상환 잔액", "year"),
    "pssrpCptalUseDtls": ReportApi("공모자금의 사용내역", "year"),
    "prvsrpCptalUseDtls": ReportApi("사모자금의 사용내역", "year"),
    "accnutAdtorNmNdAdtOpinion": ReportApi("회계감사인의 명칭 및 감사의견", "year"),
    "adtServcCnclsSttus": ReportApi("감사용역체결현황", "year"),
    "accnutAdtorNonAdtServcCnclsSttus": ReportApi(
        "회계감사인과의 비감사용역 계약체결 현황", "year"
    ),
    "outcmpnyDrctrNdChangeSttus": ReportApi("독립(사외)이사 및 그 변동현황", "year"),
    "hyslrSttus": ReportApi("최대주주 현황", "year"),
    "hyslrChgSttus": ReportApi("최대주주 변동현황", "year"),
    "mrhlSttus": ReportApi("소액주주 현황", "year"),
    "exctvSttus": ReportApi("임원 현황", "year"),
    "empSttus": ReportApi("직원 현황", "year"),
    "unrstExctvMendngSttus": ReportApi("미등기임원 보수현황", "year"),
    "drctrAdtAllMendngSttusGmtsckConfmAmount": ReportApi(
        "이사·감사 전체의 보수현황(주주총회 승인금액)", "year"
    ),
    "hmvAuditAllSttus": ReportApi(
        "이사·감사 전체의 보수현황(보수지급금액 - 이사·감사 전체)", "year"
    ),
    "drctrAdtAllMendngSttusMendngPymntamtTyCl": ReportApi(
        "이사·감사 전체의 보수현황(보수지급금액 - 유형별)", "year"
    ),
    "hmvAuditIndvdlBySttus": ReportApi("이사·감사의 개인별 보수현황(5억원 이상)", "year"),
    "indvdlByPay": ReportApi("개인별 보수지급 금액(5억이상 상위5인)", "year"),
    "otrCprInvstmntSttus": ReportApi("타법인 출자현황", "year"),
    "fnlttSinglAcnt": ReportApi("단일회사 주요계정", "year"),
    "fnlttSinglIndx": ReportApi("단일회사 주요 재무지표", "index"),
    "majorstock": ReportApi("대량보유 상황보고", "company"),
    "elestock": ReportApi("임원ㆍ주요주주 소유보고", "company"),
    "astInhtrfEtcPtbkOpt": ReportApi("자산양수도(기타), 풋백옵션", "period"),
    "dfOcr": ReportApi("부도발생", "period"),
    "bsnSp": ReportApi("영업정지", "period"),
    "ctrcvsBgrq": ReportApi("회생절차 개시신청", "period"),
    "dsRsOcr": ReportApi("해산사유 발생", "period"),
    "piicDecsn": ReportApi("유상증자 결정", "period"),
    "fricDecsn": ReportApi("무상증자 결정", "period"),
    "pifricDecsn": ReportApi("유무상증자 결정", "period"),
    "crDecsn": ReportApi("감자 결정", "period"),
    "bnkMngtPcbg": ReportApi("채권은행 등의 관리절차 개시", "period"),
    "lwstLg": ReportApi("소송 등의 제기", "period"),
    "ovLstDecsn": ReportApi("해외 증권시장 주권등 상장 결정", "period"),
    "ovDlstDecsn": ReportApi("해외 증권시장 주권등 상장폐지 결정", "period"),
    "ovLst": ReportApi("해외 증권시장 주권등 상장", "period"),
    "ovDlst": ReportApi("해외 증권시장 주권등 상장폐지", "period"),
    "cvbdIsDecsn": ReportApi("전환사채권 발행결정", "period"),
    "bdwtIsDecsn": ReportApi("신주인수권부사채권 발행결정", "period"),
    "exbdIsDecsn": ReportApi("교환사채권 발행결정", "period"),
    "bnkMngtPcsp": ReportApi("채권은행 등의 관리절차 중단", "period"),
    "wdCocobdIsDecsn": ReportApi("상각형 조건부자본증권 발행결정", "period"),
    "tsstkAqDecsn": ReportApi("자기주식 취득 결정", "period"),
    "tsstkDpDecsn": ReportApi("자기주식 처분 결정", "period"),
    "tsstkAqTrctrCnsDecsn": ReportApi("자기주식취득 신탁계약 체결 결정", "period"),
    "tsstkAqTrctrCcDecsn": ReportApi("자기주식취득 신탁계약 해지 결정", "period"),
    "bsnInhDecsn": ReportApi("영업양수 결정", "period"),
    "bsnTrfDecsn": ReportApi("영업양도 결정", "period"),
    "tgastInhDecsn": ReportApi("유형자산 양수 결정", "period"),
    "tgastTrfDecsn": ReportApi("유형자산 양도 결정", "period"),
    "otcprStkInvscrInhDecsn": ReportApi("타법인 주식 및 출자증권 양수결정", "period"),
    "otcprStkInvscrTrfDecsn": ReportApi("타법인 주식 및 출자증권 양도결정", "period"),
    "stkrtbdInhDecsn": ReportApi("주권 관련 사채권 양수 결정", "period"),
    "stkrtbdTrfDecsn": ReportApi("주권 관련 사채권 양도 결정", "period"),
    "cmpMgDecsn": ReportApi("회사합병 결정", "period"),
    "cmpDvDecsn": ReportApi("회사분할 결정", "period"),
    "cmpDvmgDecsn": ReportApi("회사분할합병 결정", "period"),
    "stkExtrDecsn": ReportApi("주식교환·이전 결정", "period"),
}

_XBRL_ENDPOINT = "fnlttXbrl.xml"
_STATUS_KEYS = frozenset({"status", "message"})
_CORP_CODE_FIELDS = ("corp_code", "corp_name", "corp_eng_name", "stock_code", "modify_date")
_NO_FILE_STATUSES = frozenset({STATUS_NO_DATA, STATUS_NO_FILE})
_RCEPT_NO = re.compile(r"[0-9]{14}", re.ASCII)
_YEAR_TEXT = re.compile(r"[0-9]{4}", re.ASCII)
_DAY_TEXT = re.compile(r"[0-9]{8}", re.ASCII)
_SJ_DIV = re.compile(r"[A-Z]+[0-9]", re.ASCII)
_REPORT_NM = re.compile(
    rf"((?:\[[^\[\]]+\]\s*)*)({'|'.join(PERIODIC_REPORTS)})\s*\(([0-9]{{4}})\.([0-9]{{2}})\)"
)


class OpenDartClient:
    """OpenDART 공개 API를 표준 라이브러리만으로 호출한다.

    키는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_OPENDART_API_KEY` 환경 변수를 읽는다.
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
        return f"OpenDartClient(api_key={self._api_key.masked()})"

    def corp_codes(self, *, max_bytes: int = MAX_CORP_CODE_XML_BYTES) -> list[dict[str, str]]:
        """고유번호·회사명·종목코드·변경일자 목록을 모두 읽는다.

        응답은 ZIP(binary)이고 그 안 XML의 `<list>`마다 문서화된 다섯 필드를 꺼낸다.
        ZIP이 아닌 응답은 JSON 오류로 보고 상태 코드에 따라 오류를 내며, `013`은
        빈 목록으로 본다.
        """
        with masked_errors(self._api_key.secret):
            status, body = self._get("corpCode.xml", {})
            if status == HTTP_OK and _looks_like_zip(body):
                rows = _parse_corp_codes(_zip_xml(body, max_bytes=max_bytes))
                return mask_secret_in_rows(rows, self._api_key.secret)
            payload = _decode_error_payload(body)
            if (
                status == HTTP_OK
                and payload is not None
                and _text(payload.get("status")) == STATUS_NO_DATA
            ):
                return []
            raise _error_from_body(body, status)

    def company(self, corp_code: str) -> dict[str, Any]:
        """기업 개황 한 건을 읽는다. 데이터가 없으면(013) 빈 사전."""
        payload = self._call("company.json", {"corp_code": _text(corp_code)})
        if _text(payload.get("status")) == STATUS_NO_DATA:
            return {}
        row = {key: value for key, value in payload.items() if key not in _STATUS_KEYS}
        return mask_secret_in_rows([row], self._api_key.secret)[0]

    def disclosures(
        self,
        *,
        corp_code: str | None = None,
        bgn_de: str | None = None,
        end_de: str | None = None,
        pblntf_ty: str | None = None,
        page_count: int = MAX_PAGE_COUNT,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        """공시 목록을 `total_page`까지 `page_no`를 넘기며 모두 모은다.

        `max_pages`를 주면 그 수만큼만 받는다(문서의 `page_count` 상한 100을 넘는
        값은 `ValueError`). 받을 쪽이 상한을 넘으면 `TooManyPagesError`를 내고, 행이 있는
        쪽의 쪽 번호가 요청한 값과 다르면 `ApiError`를 낸다.
        """
        if not 1 <= page_count <= MAX_PAGE_COUNT:
            raise ValueError(f"page_count는 1~{MAX_PAGE_COUNT} 사이여야 합니다.")
        if max_pages is not None and max_pages < 1:
            raise ValueError("max_pages는 1 이상이어야 합니다.")
        base = _optional_params(
            corp_code=corp_code, bgn_de=bgn_de, end_de=end_de, pblntf_ty=pblntf_ty
        )
        rows: list[dict[str, Any]] = []
        page_no = 1
        while True:
            params = {**base, "page_no": str(page_no), "page_count": str(page_count)}
            payload = self._call("list.json", params)
            if _text(payload.get("status")) == STATUS_NO_DATA:
                break
            page_rows = mask_secret_in_rows(_rows(payload), self._api_key.secret)
            echoed = read_int(payload.get("page_no"))
            check_page_echo(SERVICE, "page_no", page_no, echoed, has_rows=bool(page_rows))
            rows.extend(page_rows)
            if max_pages is not None and page_no >= max_pages:
                break
            total_page = _int_field(payload, "total_page")
            if total_page is None or page_no >= total_page:
                break
            next_page = page_no + 1
            last_page = total_page
            if max_pages is not None:
                last_page = min(last_page, max_pages)
            check_page_limit(SERVICE, next_page, last_page)
            page_no = next_page
        return rows

    def financial_statements(
        self,
        corp_code: str,
        bsns_year: str,
        reprt_code: str,
        fs_div: str = "CFS",
    ) -> list[dict[str, Any]]:
        """단일회사 전체 재무제표를 계정과목별 행으로 읽는다."""
        if reprt_code not in REPORT_CODES:
            raise ValueError(f"보고서 코드는 {', '.join(REPORT_CODES)} 중 하나여야 합니다.")
        if fs_div not in FS_DIVISIONS:
            raise ValueError(f"fs_div는 {', '.join(FS_DIVISIONS)} 중 하나여야 합니다.")
        params = {
            "corp_code": _text(corp_code),
            "bsns_year": _text(bsns_year),
            "reprt_code": reprt_code,
            "fs_div": fs_div,
        }
        rows = _rows(self._call("fnlttSinglAcntAll.json", params))
        return mask_secret_in_rows(rows, self._api_key.secret)

    def report(
        self,
        name: str,
        corp_code: str,
        *,
        bsns_year: str | None = None,
        reprt_code: str = DEFAULT_REPORT_CODE,
        idx_cl_code: str | None = None,
        bgn_de: str | None = None,
        end_de: str | None = None,
    ) -> list[dict[str, Any]]:
        """목록으로 답하는 보고서 API 하나를 이름으로 불러 평평한 행 목록을 돌려준다.

        표에 없는 이름은 요청을 보내지 않고 `ValueError`로 거부한다. 데이터 없음(013)은 빈
        목록이고, 다른 오류 상태와 키 가리기는 `financial_statements`와 같다.
        """
        api = REPORT_APIS.get(name)
        if api is None:
            raise ValueError("OpenDART 보고서 API 이름이 아닙니다.")
        params = {"corp_code": _text(corp_code)}
        if api.kind in ("year", "index"):
            if bsns_year is None or _YEAR_TEXT.fullmatch(_text(bsns_year)) is None:
                raise ValueError("bsns_year는 4자리 숫자여야 합니다.")
            if reprt_code not in REPORT_CODES:
                raise ValueError(f"보고서 코드는 {', '.join(REPORT_CODES)} 중 하나여야 합니다.")
            params["bsns_year"] = _text(bsns_year)
            params["reprt_code"] = reprt_code
        if api.kind == "index":
            if idx_cl_code is None or idx_cl_code not in INDEX_CODES:
                raise ValueError(f"idx_cl_code는 {', '.join(INDEX_CODES)} 중 하나여야 합니다.")
            params["idx_cl_code"] = idx_cl_code
        if api.kind == "period":
            if bgn_de is None or _DAY_TEXT.fullmatch(_text(bgn_de)) is None:
                raise ValueError("bgn_de는 8자리 날짜여야 합니다.")
            if end_de is None or _DAY_TEXT.fullmatch(_text(end_de)) is None:
                raise ValueError("end_de는 8자리 날짜여야 합니다.")
            if _text(end_de) < _text(bgn_de):
                raise ValueError("end_de는 bgn_de보다 앞설 수 없습니다.")
            params["bgn_de"] = _text(bgn_de)
            params["end_de"] = _text(end_de)
        rows = _rows(self._call(f"{name}.json", params))
        return mask_secret_in_rows(rows, self._api_key.secret)

    def xbrl_file(self, rcept_no: str, reprt_code: str) -> bytes | None:
        """원본 XBRL ZIP을 받은 그대로 돌려준다. 파일이 없으면(013·014) `None`.

        OpenDART는 보고서 코드가 틀려도 오류 없이 그 접수번호의 파일을 준다. 받은 파일이 어느
        보고서인지는 이 코드가 아니라 공시 목록의 보고서명으로 정한다.
        """
        token = rcept_no.strip() if isinstance(rcept_no, str) else ""
        if _RCEPT_NO.fullmatch(token) is None:
            raise ValueError("rcept_no는 14자리 숫자여야 합니다.")
        if not isinstance(reprt_code, str) or reprt_code not in REPORT_CODES:
            raise ValueError(f"보고서 코드는 {', '.join(REPORT_CODES)} 중 하나여야 합니다.")
        with masked_errors(self._api_key.secret):
            status, body = self._get(_XBRL_ENDPOINT, {"rcept_no": token, "reprt_code": reprt_code})
            if status == HTTP_OK:
                if _looks_like_zip(body):
                    _check_xbrl_zip(body)
                    return body
                payload = _decode_error_payload(body)
                if payload is not None and _text(payload.get("status")) in _NO_FILE_STATUSES:
                    return None
            raise _error_from_body(body, status)

    def xbrl_taxonomy(self, sj_div: str) -> list[dict[str, Any]]:
        """재무제표 종류에 맞는 XBRL 표준 계정과목 행을 읽는다. 없으면(013) 빈 목록."""
        code = sj_div.strip() if isinstance(sj_div, str) else ""
        if _SJ_DIV.fullmatch(code) is None:
            raise ValueError("sj_div는 영문 대문자 뒤에 숫자 한 자리가 오는 코드여야 합니다.")
        payload = self._call("xbrlTaxonomy.json", {"sj_div": code})
        rows = _rows(payload)
        for row in rows:
            if "sj_div" not in row:
                row["sj_div"] = code
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _get(self, endpoint: str, params: Mapping[str, str]) -> tuple[int, bytes]:
        """키를 붙인 주소로 GET을 보낸다(호출 사이 최소 간격 적용)."""
        query = dict(params)
        query[KEY_PARAM] = self._api_key.secret
        url = f"{BASE_URL}/{endpoint}?{urllib.parse.urlencode(query)}"
        self._limiter.wait()
        return self._transport(url, self._timeout)

    def _call(self, endpoint: str, params: Mapping[str, str]) -> dict[str, Any]:
        """공통 상태 코드를 검사하며 JSON 응답 하나를 받아 온다.

        `status`가 없거나 문자열이 아니거나 비어 있으면 성공으로 보지 않고
        `invalid-response` 오류를 낸다. 오류의 글에서는 키 값을 가린다.
        """
        with masked_errors(self._api_key.secret):
            return self._checked_payload(endpoint, params)

    def _checked_payload(self, endpoint: str, params: Mapping[str, str]) -> dict[str, Any]:
        """요청을 보내고, 상태 코드를 검사한 JSON 객체를 돌려준다."""
        status, body = self._get(endpoint, params)
        payload = decode_json_object(body)
        if status != HTTP_OK:
            if payload is None:
                raise _error_from_body(body, status)
            raise _status_error(payload, status)
        if payload is None:
            raise ApiError(
                SERVICE, "invalid-response", "응답이 JSON 객체가 아닙니다.", status=status
            )
        code = _text(payload.get("status"))
        if not code:
            raise ApiError(
                SERVICE, "invalid-response", "응답에 상태 코드가 없습니다.", status=status
            )
        if code not in (STATUS_OK, STATUS_NO_DATA):
            raise _status_error(payload, status)
        return payload


class PeriodicReport(NamedTuple):
    """정기보고서의 이름에서 읽은 것 — 종류, 정정 공시인지, 보고 기간의 마지막 날."""

    name: str
    amended: bool
    period_end: date

    @property
    def code(self) -> str:
        """원본 XBRL을 부를 때 쓰는 보고서 코드.

        분기보고서는 12월 결산으로 보고 고른다. 결산월이 다른 회사면 1분기와 3분기가 바뀔 수
        있지만, OpenDART는 코드가 틀려도 그 접수번호의 파일을 준다.
        """
        if self.name == "사업보고서":
            return "11011"
        if self.name == "반기보고서":
            return "11012"
        return "11013" if self.period_end.month <= 6 else "11014"


def periodic_report(report_nm: object) -> PeriodicReport | None:
    """공시 목록의 보고서명을 읽는다. 사업·반기·분기보고서가 아니면 `None`이다.

    이름 앞에 `[기재정정]`, `[첨부추가]` 같은 표시가 있으면 정정 공시로 본다. 유동화전문회사나
    회계법인의 보고서처럼 이름이 비슷한 다른 서류는 받지 않는다.
    """
    match = _REPORT_NM.fullmatch(report_nm.strip()) if isinstance(report_nm, str) else None
    if match is None:
        return None
    marks, name, year, month = match.groups()
    try:
        last_day = calendar.monthrange(int(year), int(month))[1]
        return PeriodicReport(name, bool(marks), date(int(year), int(month), last_day))
    except ValueError:
        return None


def xbrl_url(rcept_no: str, reprt_code: str) -> str:
    """원본 XBRL을 받는 주소에서 키를 뺀 것."""
    query = urllib.parse.urlencode({"rcept_no": rcept_no, "reprt_code": reprt_code})
    return f"{BASE_URL}/{_XBRL_ENDPOINT}?{query}"


def report_code(report_nm: str, fiscal_month: str) -> str:
    """정기보고서명과 결산월(`fiscal_month`)로 보고서 코드를 구한다."""
    month_text = fiscal_month.strip() if isinstance(fiscal_month, str) else ""
    if not (month_text.isascii() and month_text.isdigit() and len(month_text) <= 2):
        raise ValueError("fiscal_month는 1부터 12 사이의 달이어야 합니다.")
    fy_month = int(month_text)
    if not 1 <= fy_month <= 12:
        raise ValueError("fiscal_month는 1부터 12 사이의 달이어야 합니다.")
    match = _REPORT_NM.fullmatch(report_nm.strip()) if isinstance(report_nm, str) else None
    if match is None:
        raise ValueError("보고서명은 정기보고서 이름과 (YYYY.MM) 모양이어야 합니다.")
    _, name, year_text, report_month_text = match.groups()
    month = int(report_month_text)
    if int(year_text) < 1 or not 1 <= month <= 12:
        raise ValueError("보고서명의 연월이 올바르지 않습니다.")
    if name == "사업보고서":
        return "11011"
    if name == "반기보고서":
        return "11012"
    offset = (month - fy_month) % 12
    if offset == 3:
        return "11013"
    if offset == 9:
        return "11014"
    raise ValueError("분기보고서의 월은 결산월로부터 3개월 또는 9개월 뒤여야 합니다.")


def collect_opendart(
    out_dir: Path,
    *,
    corp_code: str,
    bgn_de: str,
    end_de: str,
    bsns_year: str | None = None,
    reprt_code: str = DEFAULT_REPORT_CODE,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> list[Path]:
    """기업 개황·공시 목록·(연도를 주면) 전체 재무제표를 `out_dir`에 CSV로 저장한다.

    만든 파일 경로를 저장 순서대로 돌려준다. 저장 파일은 `company.csv`,
    `disclosures.csv`, 그리고 `bsns_year`가 있을 때만 `financial_statements.csv`다.
    """
    if bsns_year is not None and not isinstance(bsns_year, str):
        raise ValueError("bsns_year는 문자열이어야 합니다.")
    client = OpenDartClient(api_key, transport=transport, limiter=limiter)
    directory = Path(out_dir)
    company = client.company(corp_code)
    disclosures = client.disclosures(corp_code=corp_code, bgn_de=bgn_de, end_de=end_de)
    statements = None
    if bsns_year and bsns_year.strip():
        statements = client.financial_statements(corp_code, bsns_year.strip(), reprt_code)
    directory.mkdir(parents=True, exist_ok=True)
    paths = [
        write_rows_csv([company], directory / "company.csv"),
        write_rows_csv(disclosures, directory / "disclosures.csv"),
    ]
    if statements is not None:
        paths.append(write_rows_csv(statements, directory / "financial_statements.csv"))
    return paths


def _text(value: Any) -> str:
    """JSON 값을 다듬은 문자열로 바꾼다. 문자열이 아니면 빈 문자열."""
    if isinstance(value, str):
        return value.strip()
    return ""


def _int_field(payload: Mapping[str, Any], name: str) -> int | None:
    """JSON 값에서 정수를 꺼낸다. 정수나 짧은 ASCII 숫자 문자열이 아니면 `None`."""
    return read_int(payload.get(name))


def _optional_params(**values: str | None) -> dict[str, str]:
    """값을 다듬어 남은 것만 요청 인자 사전으로 만든다(빈 값·공백뿐인 값은 뺀다).

    값이 글도 `None`도 아니면 보내기 전에 `ValueError`를 낸다.
    """
    params: dict[str, str] = {}
    for name, value in values.items():
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"{name}는 문자열이어야 합니다.")
        cleaned = value.strip()
        if cleaned:
            params[name] = cleaned
    return params


def _decode_error_payload(body: bytes) -> dict[str, Any] | None:
    """오류 응답 본문을 JSON으로 먼저, 안 되면 XML로 읽어 상태·메시지를 꺼낸다."""
    payload = decode_json_object(body)
    if payload is not None:
        return payload
    return _decode_xml_status(body)


def _decode_xml_status(body: bytes) -> dict[str, Any] | None:
    """XML 오류 응답(`<result><status>…</status>`)에서 상태·메시지를 꺼낸다."""
    try:
        reject_dtd_declarations(body)
        root = ElementTree.fromstring(body)
    except (DtdDeclarationError, ElementTree.ParseError, ValueError, LookupError):
        return None
    status = (root.findtext("status") or "").strip()
    if not status:
        return None
    return {"status": status, "message": (root.findtext("message") or "").strip()}


def _status_error(payload: Mapping[str, Any], http_status: int) -> ApiError:
    """응답의 상태 코드·메시지로 오류를 만든다. 020은 `ApiLimitExceeded`."""
    code = _text(payload.get("status")) or str(http_status)
    message = _text(payload.get("message")) or STATUS_CODES.get(code, "")
    if code == STATUS_LIMIT_EXCEEDED:
        return ApiLimitExceeded(SERVICE, code, message, status=http_status)
    return ApiError(SERVICE, code, message, status=http_status)


def _error_from_body(body: bytes, http_status: int) -> ApiError:
    """오류 응답 본문에서 상태 코드·메시지를 읽어 오류로 만든다."""
    payload = _decode_error_payload(body)
    if payload is None:
        return ApiError(
            SERVICE, str(http_status), "응답을 해석하지 못했습니다.", status=http_status
        )
    return _status_error(payload, http_status)


def _rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """응답의 `list`를 행 목록으로 꺼낸다. 객체 하나도 행 하나로 받는다.

    빈 객체는 행으로 받지 않는다.
    """
    if _text(payload.get("status")) == STATUS_NO_DATA:
        return []
    raw = payload.get("list")
    if isinstance(raw, dict):
        raw = [raw] if raw else []
    if not isinstance(raw, list):
        return []
    return [
        {str(key): value for key, value in item.items()}
        for item in raw
        if isinstance(item, dict) and item
    ]


def _looks_like_zip(body: bytes) -> bool:
    """ZIP 파일 시그니처(`PK`)로 시작하는지 본다."""
    return body.startswith(b"PK")


def _check_xbrl_zip(data: bytes) -> None:
    """XBRL ZIP이 잘리거나 깨지지 않았는지 확인한다."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            bad_name = archive.testzip()
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, ValueError):
        # 암호가 걸렸거나 압축 방법을 모르는 ZIP이면 RuntimeError나 NotImplementedError가 난다.
        raise ApiError(SERVICE, INVALID_ZIP, "XBRL ZIP이 온전하지 않습니다.") from None
    if bad_name is not None:
        raise ApiError(SERVICE, INVALID_ZIP, "XBRL ZIP이 온전하지 않습니다.")


def _zip_xml(data: bytes, *, max_bytes: int) -> bytes:
    """ZIP 안의 XML 하나를 꺼낸다. ZIP이 깨졌으면 `ApiError`."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _first_xml(archive, max_bytes)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, ValueError):
        # 암호가 걸렸거나 압축 방법을 모르는 ZIP이면 RuntimeError나 NotImplementedError가 난다.
        raise ApiError(SERVICE, INVALID_ZIP, "고유번호 ZIP을 열 수 없습니다.") from None


def _first_xml(archive: zipfile.ZipFile, max_bytes: int) -> bytes:
    """ZIP의 첫 XML 항목을 크기 상한 안에서 읽는다."""
    for info in archive.infolist():
        if info.is_dir() or not info.filename.lower().endswith(".xml"):
            continue
        with archive.open(info) as handle:
            return read_limited(handle, max_bytes)
    raise ApiError(SERVICE, INVALID_ZIP, "고유번호 ZIP 안에 XML 파일이 없습니다.")


def _parse_corp_codes(xml_bytes: bytes) -> list[dict[str, str]]:
    """고유번호 XML의 `<list>`마다 문서화된 다섯 필드를 꺼낸다.

    DTD·엔티티 선언이 있는 XML은 인코딩과 상관없이 `invalid-xml` 오류로 거부한다.
    """
    try:
        reject_dtd_declarations(xml_bytes)
    except DtdDeclarationError:
        raise ApiError(
            SERVICE, "invalid-xml", "DTD·엔티티 선언이 있는 XML은 받지 않습니다."
        ) from None
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError:
        raise ApiError(SERVICE, "invalid-xml", "고유번호 XML을 해석하지 못했습니다.") from None
    return [
        {field: (node.findtext(field) or "").strip() for field in _CORP_CODE_FIELDS}
        for node in root.iter("list")
    ]
