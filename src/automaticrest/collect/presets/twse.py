"""대만 증권거래소 프리셋 — 상장사 목록, 재무제표, 월 매출, 중대 공시 수집.

증권거래소의 OpenAPI를 쓴다. 키는 필요 없다. 조건을 받지 않고 언제나 가장 최근 것만 주므로, 지난
기간의 값은 그때그때 모아 두어야 한다. 연도는 민국년(서기에서 1911을 뺀 수)이다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    DEFAULT_TIMEOUT,
    INVALID_RESPONSE,
    ApiError,
    RateLimiter,
    Transport,
    decode_json,
    urllib_transport,
    write_rows_csv,
)

SERVICE = "twse"
BASE_URL = "https://openapi.twse.com.tw/v1"

HTTP_OK = 200

#: 재무제표를 나누어 놓은 업종. 업종마다 칸이 다르다.
INDUSTRIES = {
    "ci": "일반",
    "basi": "은행",
    "bd": "증권·선물",
    "fh": "금융지주",
    "ins": "보험",
    "mim": "기타",
}
#: 거래소가 자료를 뽑은 날. 값이 그대로여도 날마다 바뀐다.
REPORT_DATE = "出表日期"

_COMPANIES = "t187ap03_L"
_ANNOUNCEMENTS = "t187ap04_L"
_MONTHLY_REVENUES = "t187ap05_L"
_INCOME_STATEMENTS = "t187ap06_L"
_BALANCE_SHEETS = "t187ap07_L"


class TwseClient:
    """대만 증권거래소 OpenAPI를 표준 라이브러리만으로 호출한다.

    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """전송·간격 제한 도구를 준비한다."""
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def companies(self) -> list[dict[str, Any]]:
        """지금 상장된 회사의 이름, 종목 코드, 업종, 주소, 자본금을 읽는다."""
        return self._rows(_COMPANIES)

    def income_statements(self, industry: str = "ci") -> list[dict[str, Any]]:
        """업종 하나의 최근 분기 손익계산서를 읽는다. 값은 1월부터 그 분기까지의 합이다."""
        return self._rows(f"{_INCOME_STATEMENTS}_{_check_industry(industry)}")

    def balance_sheets(self, industry: str = "ci") -> list[dict[str, Any]]:
        """업종 하나의 최근 분기 재무상태표를 읽는다."""
        return self._rows(f"{_BALANCE_SHEETS}_{_check_industry(industry)}")

    def monthly_revenues(self) -> list[dict[str, Any]]:
        """회사마다 최근 달의 매출을 읽는다."""
        return self._rows(_MONTHLY_REVENUES)

    def announcements(self) -> list[dict[str, Any]]:
        """최근 하루의 중대 공시를 본문까지 읽는다."""
        return self._rows(_ANNOUNCEMENTS)

    def _rows(self, name: str) -> list[dict[str, Any]]:
        """자료 하나를 모두 읽는다. 칸 이름과 글자 값의 앞뒤 빈칸은 뗀다."""
        self._limiter.wait()
        status, body = self._transport(f"{BASE_URL}/opendata/{name}", self._timeout)
        if status != HTTP_OK:
            raise ApiError(SERVICE, str(status), "자료를 받지 못했습니다.", status=status)
        rows = decode_json(body)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ApiError(
                SERVICE, INVALID_RESPONSE, "응답이 JSON 행의 목록이 아닙니다.", status=status
            )
        return [{name.strip(): _trimmed(value) for name, value in row.items()} for row in rows]


def collect_twse(
    out_dir: Path,
    *,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> list[Path]:
    """상장사 목록, 모든 업종의 재무제표, 월 매출, 중대 공시를 `out_dir`에 CSV 다섯 개로 저장한다.

    만든 파일 경로를 `twse_companies.csv`, `twse_income_statements.csv`, `twse_balance_sheets.csv`,
    `twse_monthly_revenues.csv`, `twse_announcements.csv`의 차례로 돌려준다.
    """
    client = TwseClient(transport=transport, limiter=limiter)
    tables = {
        "companies": client.companies(),
        "income_statements": [
            {"industry": name, **row}
            for name in INDUSTRIES
            for row in client.income_statements(name)
        ],
        "balance_sheets": [
            {"industry": name, **row} for name in INDUSTRIES for row in client.balance_sheets(name)
        ],
        "monthly_revenues": client.monthly_revenues(),
        "announcements": client.announcements(),
    }
    folder = Path(out_dir)
    return [write_rows_csv(rows, folder / f"twse_{name}.csv") for name, rows in tables.items()]


def _check_industry(industry: str) -> str:
    """재무제표를 나눈 업종 가운데 하나인지 확인한다."""
    if industry not in INDUSTRIES:
        raise ValueError(f"업종은 {', '.join(INDUSTRIES)} 중 하나여야 합니다.")
    return industry


def _trimmed(value: Any) -> Any:
    """글자면 앞뒤 빈칸을 뗀다."""
    return value.strip() if isinstance(value, str) else value
