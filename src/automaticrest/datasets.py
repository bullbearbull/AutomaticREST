"""데이터셋 — 저장할 표의 이름과 열쇠, 수집을 조각으로 나누는 방법."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from automaticrest.collect.client import RateLimiter, Transport
from automaticrest.collect.presets import worldbank


@dataclass(frozen=True)
class Dataset:
    """저장소의 표 하나. `key`는 행 하나를 가리키는 칸들이고, 열쇠가 같으면 같은 행이다."""

    name: str
    connection: str
    key: tuple[str, ...]


@dataclass(frozen=True)
class Piece:
    """한 번에 받아 한 번에 저장하는 단위. `fetch`는 받은 행을 모두 돌려준다."""

    conditions: Mapping[str, object]
    fetch: Callable[[Transport, RateLimiter], list[dict[str, Any]]]


@dataclass(frozen=True)
class Plan:
    """수집 하나 — 어느 데이터셋을 어떤 조건으로, 어떤 조각으로 나눠 받는지."""

    dataset: Dataset
    conditions: Mapping[str, object]
    pieces: Sequence[Piece]


#: 세계은행의 나라별 지표 값. 지역·소득 묶음에는 ISO3 코드가 없는 것이 있어 `country_id`를 쓴다.
WORLDBANK_DATA = Dataset(
    "worldbank_data",
    worldbank.SERVICE,
    key=(worldbank.SOURCE_COLUMN, "indicator_id", "country_id", "date"),
)


def worldbank_data(
    indicators: str | Iterable[str],
    countries: str | Iterable[str] = "all",
    *,
    date: str | None = None,
    mrv: int | None = None,
    mrnev: int | None = None,
    source: int | None = None,
) -> Plan:
    """세계은행 지표 값의 수집을 지표마다 한 조각으로 나눈다.

    인자는 `automaticrest.collect.presets.worldbank.collect_worldbank`와 같다. 조건이 잘못되면
    요청을 보내기 전에 여기서 `ValueError`를 낸다.
    """
    names, codes = worldbank.check_data_conditions(
        indicators, countries, date=date, mrv=mrv, mrnev=mrnev, source=source
    )
    options = {"date": date, "mrv": mrv, "mrnev": mrnev, "source": source}
    shared = {
        "countries": codes,
        **{name: value for name, value in options.items() if value is not None},
    }

    def piece(indicator: str) -> Piece:
        def fetch(transport: Transport, limiter: RateLimiter) -> list[dict[str, Any]]:
            client = worldbank.WorldBankClient(transport=transport, limiter=limiter)
            return client.data(
                indicator,
                codes,
                date=date,
                mrv=mrv,
                mrnev=mrnev,
                source=source,
                with_source=True,
            )

        return Piece({"indicator": indicator, **shared}, fetch)

    return Plan(WORLDBANK_DATA, {"indicators": names, **shared}, [piece(name) for name in names])
