"""대만 증권거래소 프리셋 — 상장사 목록, 재무제표, 월 매출, 중대 공시 수집.

증권거래소의 OpenAPI를 쓴다. 키는 필요 없다. 조건을 받지 않고 언제나 가장 최근 것만 주므로, 지난
기간의 값은 그때그때 모아 두어야 한다. 연도는 민국년(서기에서 1911을 뺀 수)이다.
"""

from __future__ import annotations

import math
import re
import sys
from collections import Counter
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
#: 중대 공시에서 발언 시각이 들어 있는 칸.
SPEAKER_TIME = "發言時間"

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
        self._timeout = _check_timeout(timeout)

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
        """자료 하나를 모두 읽는다.

        칸 이름과 글자 값의 앞뒤 빈칸은 뗀다. 숫자 문자 참조(&#22531;)를 원래 글자로 되살리고,
        발언 시각 칸은 여섯 자리로 맞춘다.
        """
        self._limiter.wait()
        status, body = self._transport(f"{BASE_URL}/opendata/{name}", self._timeout)
        if status != HTTP_OK:
            raise ApiError(SERVICE, str(status), "자료를 받지 못했습니다.", status=status)
        # 본문 앞의 UTF-8 바이트 순서 표시는 JSON의 일부가 아니다.
        rows = decode_json(body.removeprefix(b"\xef\xbb\xbf"))
        # JSON에 없는 NaN·Infinity 상수는 실수 값으로 행에 들이지 않는다.
        if _has_nonfinite(rows):
            raise ApiError(
                SERVICE, INVALID_RESPONSE, "응답이 JSON 행의 목록이 아닙니다.", status=status
            )
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ApiError(
                SERVICE, INVALID_RESPONSE, "응답이 JSON 행의 목록이 아닙니다.", status=status
            )
        cleaned: list[dict[str, Any]] = []
        for row in rows:
            entry: dict[str, Any] = {}
            names = Counter(_trimmed(_decoded(key)) for key in row)
            for key, value in row.items():
                column: str = _trimmed(_decoded(key))
                # 풀어 쓴 이름이 겹치면 한쪽 값이 사라지지 않게 받은 이름을 그대로 쓴다.
                if names[column] > 1:
                    column = key
                text = _trimmed(_decoded(value))
                entry[column] = _fixed_time(text) if column == SPEAKER_TIME else text
            cleaned.append(entry)
        return cleaned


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


#: 거래소가 드문 글자를 숫자로 옮겨 보내는 참조. &#22531;와 &#x5803;의 두 모양이다.
_NUMERIC_REFERENCE = re.compile("&#(?:[0-9]+|[xX][0-9A-Fa-f]+);")
#: 기본 다국어 평면 밖 글자를 낱글자 짝으로 나눠 보낸 참조의 앞쪽과 뒤쪽 참조.
_SURROGATE_PAIR = re.compile(
    "&#(?:[xX][dD][89aAbB][0-9A-Fa-f]{2}"
    "|55(?:29[6-9]|[3-9][0-9]{2})|56(?:[0-2][0-9]{2}|3[0-1][0-9]));"
    "&#(?:[xX][dD][c-fC-F][0-9A-Fa-f]{2}"
    "|563[2-9][0-9]|56[4-9][0-9]{2}|57[0-2][0-9]{2}|573[0-3][0-9]|5734[0-3]);"
)
#: 전각 숫자를 반각 숫자로 바꾸는 표.
_FULLWIDTH_DIGITS = str.maketrans(
    "\uff10\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19", "0123456789"
)


def _decoded(value: Any) -> Any:
    """글자 속의 숫자 문자 참조를 원래 글자로 되살린다.

    &amp;처럼 이름 붙은 참조와 글자가 아닌 값은 그대로 둔다. 널 문자나 낱글자 짝이 어긋난
    자리처럼 글자로 쓸 수 없는 수를 가리킨 참조도 그대로 둔다. 짝이 맞는 낱글자 참조 둘은
    한 글자로 합친다.
    """
    if not isinstance(value, str) or "&#" not in value:
        return value
    return _NUMERIC_REFERENCE.sub(_reference, _SURROGATE_PAIR.sub(_paired_reference, value))


def _reference_number(reference: str) -> int:
    """참조 하나가 가리키는 수를 읽는다."""
    body = reference[2:-1]
    return int(body[1:], 16) if body[0] in "xX" else int(body, 10)


def _paired_reference(match: re.Match[str]) -> str:
    """낱글자 짝 참조 둘을 한 글자로 합친다."""
    first, second = _NUMERIC_REFERENCE.findall(match.group())
    high = _reference_number(first)
    low = _reference_number(second)
    return chr(0x10000 + (high - 0xD800) * 0x400 + low - 0xDC00)


def _reference(match: re.Match[str]) -> str:
    """참조 하나를 원래 글자로 바꾼다. 글자로 쓸 수 없는 수면 참조 모양을 그대로 돌려준다."""
    number = _reference_number(match.group())
    if number == 0 or 0xD800 <= number <= 0xDFFF or number > sys.maxunicode:
        return match.group()
    return chr(number)


def _fixed_time(value: Any) -> Any:
    """발언 시각의 전각 숫자를 반각으로 바꾸고, 여섯 자리보다 짧으면 앞을 0으로 채운다."""
    if not isinstance(value, str):
        return value
    text = value.translate(_FULLWIDTH_DIGITS)
    if text.isascii() and text.isdigit() and len(text) < 6:
        return text.zfill(6)
    return text


def _check_timeout(value: object) -> float:
    """`timeout`이 0보다 큰 유한한 숫자인지 확인해 실수로 돌려준다."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("timeout은 0보다 큰 숫자여야 합니다.")
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError("timeout은 0보다 큰 숫자여야 합니다.") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout은 0보다 큰 숫자여야 합니다.")
    return seconds


def _has_nonfinite(value: object) -> bool:
    """값 안에 유한하지 않은 실수가 있는지 본다."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return True
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False
