"""데이터셋의 이름과 뜻 — 데이터베이스 서버에 데이터보다 먼저 알려, 사람이 이름을 적지 않게 한다.

칸의 이름은 OpenDART 개발가이드(https://opendart.fss.or.kr/guide/main.do)의 응답 항목 이름이다.
값은 바꾸지 않는다. 받은 값이 모두 숫자인 칸에만 숫자라고 적고, 앞에 0이 올 수 있는 번호와
`20260103`처럼 붙여 쓴 날짜는 글자로 둔다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

#: 값이 드러내는 것의 등급 — L0 누구나 보아도 되는 것, L1 조심할 것, L2 사람의 이름이나 연락처.
Sensitivity = Literal["L0", "L1", "L2"]


@dataclass(frozen=True)
class ColumnDescription:
    """칸 하나의 이름과 뜻.

    `type`은 서버에 저장할 타입이다. `not_personal`은 값이 주민등록번호나 카드번호처럼 보여도
    그런 번호가 아닌 까닭이다.
    """

    label: str
    description: str = ""
    type: Literal["text", "bigint", "numeric"] = "text"
    sensitivity: Sensitivity = "L0"
    not_personal: str = ""


@dataclass(frozen=True)
class DatasetDescription:
    """데이터셋 하나의 이름과 뜻. `columns`의 열쇠는 받은 칸의 이름이다.

    `row_meaning`은 행 하나가 무엇인지, `renewed`는 원본이 정정될 때 묶음의 모든 행에서 함께
    달라지는 칸이다.
    """

    label: str
    row_meaning: str
    description: str
    columns: Mapping[str, ColumnDescription]
    renewed: tuple[str, ...] = ()


_CORP_CODE = ColumnDescription("고유번호", "공시대상회사의 고유번호 8자리")
_STOCK_CODE = ColumnDescription("종목코드", "상장회사의 종목코드 6자리")
_CORP_CLS = ColumnDescription("법인구분", "Y 유가증권시장, K 코스닥, N 코넥스, E 기타")
_RCEPT_NO = ColumnDescription("접수번호", "공시의 접수번호 14자리")


def _amount(label: str, description: str = "") -> ColumnDescription:
    """재무제표의 금액. 열세 자리가 넘으면 신분 번호처럼 보일 수 있다."""
    text = f"{description} 단위는 통화 단위(currency)를 따릅니다.".strip()
    reason = "재무제표의 금액입니다."
    return ColumnDescription(label, text, type="numeric", not_personal=reason)


_THREE_MONTHS = "분기·반기보고서의 손익계산서이면 3개월의 금액입니다."

DESCRIPTIONS: Mapping[str, DatasetDescription] = {
    "opendart_corp_code": DatasetDescription(
        "공시대상회사 고유번호",
        "회사 하나",
        "OpenDART가 회사마다 매긴 고유번호의 목록입니다.",
        {
            "corp_code": _CORP_CODE,
            "corp_name": ColumnDescription("정식명칭"),
            "corp_eng_name": ColumnDescription("영문 정식명칭"),
            "stock_code": _STOCK_CODE,
            "modify_date": ColumnDescription("최종변경일자", "YYYYMMDD"),
        },
    ),
    "opendart_company": DatasetDescription(
        "기업개황",
        "회사 하나",
        "OpenDART에 등록된 회사의 기본 정보입니다.",
        {
            "corp_code": _CORP_CODE,
            "corp_name": ColumnDescription("정식명칭"),
            "corp_name_eng": ColumnDescription("영문명칭"),
            "stock_name": ColumnDescription("종목명 또는 약식명칭", "비상장회사이면 약식명칭"),
            "stock_code": _STOCK_CODE,
            "ceo_nm": ColumnDescription("대표자명", sensitivity="L2"),
            "corp_cls": _CORP_CLS,
            "jurir_no": ColumnDescription(
                "법인등록번호",
                sensitivity="L1",
                not_personal="회사의 법인등록번호입니다. 사람의 번호가 아닙니다.",
            ),
            "bizr_no": ColumnDescription("사업자등록번호", sensitivity="L1"),
            "adres": ColumnDescription("주소"),
            "hm_url": ColumnDescription("홈페이지"),
            "ir_url": ColumnDescription("IR홈페이지"),
            "phn_no": ColumnDescription("전화번호", "회사의 대표 전화"),
            "fax_no": ColumnDescription("팩스번호"),
            "induty_code": ColumnDescription("업종코드"),
            "est_dt": ColumnDescription("설립일", "YYYYMMDD"),
            "acc_mt": ColumnDescription("결산월", "MM"),
        },
    ),
    "opendart_disclosure": DatasetDescription(
        "공시 목록",
        "회사 한 곳의 공시 한 건",
        "OpenDART에 접수된 공시의 목록입니다. 공시의 본문은 없습니다.",
        {
            "rcept_no": _RCEPT_NO,
            "corp_code": _CORP_CODE,
            "corp_name": ColumnDescription("종목명(법인명)", "상장회사는 종목명, 그 밖은 법인명"),
            "stock_code": _STOCK_CODE,
            "corp_cls": _CORP_CLS,
            "report_nm": ColumnDescription("보고서명", "앞의 [기재정정] 등은 정정한 까닭"),
            "flr_nm": ColumnDescription(
                "공시 제출인명", "회사일 때가 많고, 지분 공시는 사람일 때도 있음", sensitivity="L2"
            ),
            "rcept_dt": ColumnDescription("접수일자", "YYYYMMDD"),
            "rm": ColumnDescription(
                "비고",
                "글자마다 뜻이 있음. 소관: 유 유가증권시장, 코 코스닥, 넥 코넥스, 채 채권상장법인, "
                "공 공정거래위원회. 상태: 연 연결 포함, 정 뒤에 정정신고 있음, 철 철회됨",
            ),
        },
    ),
    "opendart_financial_statement": DatasetDescription(
        "전체 재무제표",
        "재무제표의 계정 한 줄",
        "정기보고서의 재무제표를 계정마다 적은 것입니다.",
        {
            "corp_code": _CORP_CODE,
            "bsns_year": ColumnDescription("사업 연도"),
            "reprt_code": ColumnDescription(
                "보고서 코드", "11013 1분기, 11012 반기, 11014 3분기, 11011 사업보고서"
            ),
            "fs_div": ColumnDescription("개별/연결구분", "CFS 연결, OFS 개별"),
            "rcept_no": _RCEPT_NO,
            "sj_div": ColumnDescription(
                "재무제표구분",
                "BS 재무상태표, IS 손익계산서, CIS 포괄손익계산서, CF 현금흐름표, SCE 자본변동표",
            ),
            "sj_nm": ColumnDescription("재무제표명"),
            "account_id": ColumnDescription("계정ID", "XBRL 표준계정의 ID"),
            "account_nm": ColumnDescription("계정명"),
            "account_detail": ColumnDescription("계정상세", "자본변동표에만 있음"),
            "thstrm_nm": ColumnDescription("당기명"),
            "thstrm_amount": _amount("당기금액", _THREE_MONTHS),
            "thstrm_add_amount": _amount("당기누적금액"),
            "frmtrm_nm": ColumnDescription("전기명"),
            "frmtrm_amount": _amount("전기금액"),
            "frmtrm_q_nm": ColumnDescription("전기명(분/반기)"),
            "frmtrm_q_amount": _amount("전기금액(분/반기)", _THREE_MONTHS),
            "frmtrm_add_amount": _amount("전기누적금액"),
            "bfefrmtrm_nm": ColumnDescription("전전기명", "주로 사업보고서에 있음"),
            "bfefrmtrm_amount": _amount("전전기금액", "주로 사업보고서에 있습니다."),
            "ord": ColumnDescription("계정과목 정렬순서", type="bigint"),
            "currency": ColumnDescription("통화 단위"),
        },
        # 정정한 보고서는 접수번호가 새것이고, 계정이 늘거나 줄면 차례도 달라진다.
        renewed=("rcept_no", "ord"),
    ),
}
