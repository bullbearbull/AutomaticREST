"""기상청 단기예보 조회서비스 프리셋 — 발표일자·발표시각·격자별 예보 수집."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter, Transport, write_rows_csv
from automaticrest.collect.presets.data_go_kr import DataGoKrClient

SERVICE_PATH = "/1360000/VilageFcstInfoService_2.0/getVilageFcst"
CSV_NAME = "village_forecast.csv"
DATA_TYPE = "JSON"

#: 단기예보 발표 시각 — 하루 여덟 번, 3시간 간격.
BASE_TIMES = ("0200", "0500", "0800", "1100", "1400", "1700", "2000", "2300")

_DATE_PATTERN = re.compile(r"\d{8}", re.ASCII)
_GRID_PATTERN = re.compile(r"\d+", re.ASCII)
#: 단기예보 격자의 가로·세로 칸 수. 좌표는 1부터 이 값까지다.
_GRID_LIMIT = {"nx": 149, "ny": 253}


def village_forecast(
    base_date: str,
    base_time: str,
    nx: int | str,
    ny: int | str,
    *,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> list[dict[str, Any]]:
    """한 발표 시각·한 격자의 단기예보를 모두 읽는다.

    위경도를 격자로 바꾸는 일은 부르는 쪽 몫이다.
    """
    client = DataGoKrClient(api_key, transport=transport, limiter=limiter)
    return _fetch(client, base_date, base_time, nx, ny)


def collect_village_forecast(
    out_dir: Path,
    *,
    base_date: str,
    base_time: str,
    nx: int | str,
    ny: int | str,
    api_key: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """단기예보를 받아 `village_forecast.csv`로 저장하고 경로를 돌려준다."""
    client = DataGoKrClient(api_key, transport=transport, limiter=limiter)
    rows = _fetch(client, base_date, base_time, nx, ny)
    return write_rows_csv(rows, Path(out_dir) / CSV_NAME)


def _fetch(
    client: DataGoKrClient,
    base_date: str,
    base_time: str,
    nx: int | str,
    ny: int | str,
) -> list[dict[str, Any]]:
    """확인한 인자로 단기예보 한 건을 요청한다. 다 받지 못했으면 `ApiError`다."""
    params = {
        "base_date": _check_base_date(base_date),
        "base_time": _check_base_time(base_time),
        "nx": str(_grid_value(nx, "nx")),
        "ny": str(_grid_value(ny, "ny")),
    }
    return client.get_items(SERVICE_PATH, params, data_type=DATA_TYPE, complete=True)


def _check_base_date(value: object) -> str:
    """발표일자가 `YYYYMMDD` 8자리 숫자이자 달력에 있는 날짜인지 확인한다."""
    date = value.strip() if isinstance(value, str) else ""
    if _DATE_PATTERN.fullmatch(date) is None:
        raise ValueError("base_date는 YYYYMMDD 8자리 숫자여야 합니다.")
    try:
        datetime.date(int(date[:4]), int(date[4:6]), int(date[6:]))
    except ValueError:
        raise ValueError("base_date는 달력에 없는 날짜입니다.") from None
    return date


def _check_base_time(value: object) -> str:
    """발표시각이 문서의 여덟 시각 가운데 하나인지 확인한다."""
    time = value.strip() if isinstance(value, str) else ""
    if time not in BASE_TIMES:
        raise ValueError(f"base_time은 {', '.join(BASE_TIMES)} 중 하나여야 합니다.")
    return time


def _grid_value(value: int | str, name: str) -> int:
    """격자 좌표를 격자 안의 정수로 바꾼다. 범위 밖이면 `ValueError`."""
    limit = _GRID_LIMIT[name]
    if isinstance(value, bool):
        raise ValueError(f"{name}는 정수여야 합니다.")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and _GRID_PATTERN.fullmatch(value.strip()) is not None:
        number = int(value.strip())
    else:
        raise ValueError(f"{name}는 정수여야 합니다.")
    if not 1 <= number <= limit:
        raise ValueError(f"{name}는 1부터 {limit} 사이 정수여야 합니다.")
    return number
