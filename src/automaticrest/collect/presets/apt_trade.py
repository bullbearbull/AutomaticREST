"""국토교통부 아파트 매매 실거래가 상세 프리셋 — 법정동·계약월별 거래 수집."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter, Transport, write_rows_csv
from automaticrest.collect.presets.data_go_kr import DataGoKrClient

SERVICE_PATH = "/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
CSV_NAME = "apt_trades.csv"

_LAWD_CD_PATTERN = re.compile(r"\d{5}", re.ASCII)
_DEAL_YMD_PATTERN = re.compile(r"(\d{4})(\d{2})", re.ASCII)


def apt_trades(
    lawd_cd: str,
    deal_ymd: str,
    *,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> list[dict[str, Any]]:
    """한 지역·한 달의 아파트 매매 실거래를 모두 읽는다.

    응답 필드 이름과 금액 표기(`"82,500"`)는 바꾸지 않고 그대로 둔다.
    """
    code = _check_lawd_cd(lawd_cd)
    month = _check_deal_ymd(deal_ymd)
    client = DataGoKrClient(api_key, transport=transport, limiter=limiter)
    return _fetch_month(client, code, month)


def collect_apt_trades(
    out_dir: Path,
    *,
    lawd_cd: str,
    deal_ymds: str | Sequence[str],
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """여러 달의 아파트 매매 실거래를 모아 `apt_trades.csv` 하나로 저장한다.

    `deal_ymds`는 `YYYYMM` 문자열 하나나 그 목록이다. 저장한 파일 경로를 돌려준다.
    """
    raw_months: list[object] = (
        [deal_ymds]
        if isinstance(deal_ymds, (str, bytes, bytearray, Mapping))
        or not isinstance(deal_ymds, Iterable)
        else list(deal_ymds)
    )
    if not raw_months:
        raise ValueError("DEAL_YMD는 하나 이상이어야 합니다.")
    months = list(dict.fromkeys(_check_deal_ymd(month) for month in raw_months))
    code = _check_lawd_cd(lawd_cd)
    client = DataGoKrClient(api_key, transport=transport, limiter=limiter)
    rows = [row for month in months for row in _fetch_month(client, code, month)]
    return write_rows_csv(rows, Path(out_dir) / CSV_NAME)


def _fetch_month(client: DataGoKrClient, lawd_cd: str, deal_ymd: str) -> list[dict[str, Any]]:
    """한 달치 실거래를 요청해 행 목록으로 돌려준다. 다 받지 못했으면 `ApiError`다."""
    params = {"LAWD_CD": _check_lawd_cd(lawd_cd), "DEAL_YMD": _check_deal_ymd(deal_ymd)}
    return client.get_items(SERVICE_PATH, params, complete=True)


def _check_lawd_cd(value: object) -> str:
    """법정동코드 앞 5자리(숫자)인지 확인하고 다듬은 값을 돌려준다."""
    code = value.strip() if isinstance(value, str) else ""
    if _LAWD_CD_PATTERN.fullmatch(code) is None:
        raise ValueError("LAWD_CD는 숫자 5자리여야 합니다.")
    return code


def _check_deal_ymd(value: object) -> str:
    """계약년월이 `YYYYMM` 6자리이고 연도가 1 이상, 월이 01~12인지 확인한다."""
    ymd = value.strip() if isinstance(value, str) else ""
    match = _DEAL_YMD_PATTERN.fullmatch(ymd)
    if match is None or int(match.group(1)) < 1 or not 1 <= int(match.group(2)) <= 12:
        raise ValueError("DEAL_YMD는 YYYYMM 6자리이고 월이 01~12여야 합니다.")
    return ymd
