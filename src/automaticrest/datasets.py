"""데이터셋 — 저장할 표의 이름과 열쇠, 수집을 조각으로 나누는 방법."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets import worldbank


@dataclass(frozen=True)
class Dataset:
    """저장소의 표 하나. `key`는 행을 찾는 칸들이다.

    `unique`가 참이면 열쇠가 같은 행은 하나뿐이다. 거짓이면 열쇠가 같은 행들이 한 묶음이고,
    다시 받으면 묶음을 통째로 새로 받은 것으로 바꾼다. 응답에 행 하나를 가리키는 번호가 없는
    데이터에 쓴다. `also`는 `connection`과 함께 켜야 하는 다른 연결이고, 같은 키를 쓰는 것만 된다.
    """

    name: str
    connection: str
    key: tuple[str, ...]
    unique: bool = True
    also: tuple[str, ...] = ()

    @property
    def connections(self) -> tuple[str, ...]:
        """요청을 보내는 연결 모두."""
        return (self.connection, *self.also)


class Sender(Protocol):
    """요청을 보내고 (HTTP 상태 코드, 본문)을 돌려주는 함수 꼴. 헤더도 실을 수 있다."""

    def __call__(
        self, url: str, timeout: float, headers: Mapping[str, str] | None = None
    ) -> tuple[int, bytes]:
        """요청을 보내고 상태 코드와 본문을 돌려준다."""
        ...


#: 출구, 간격 제한, API 키(필요 없는 서비스면 빈 글자)를 받아 조각의 행을 모두 돌려주는 함수.
Fetch = Callable[[Sender, RateLimiter, str], list[dict[str, Any]]]


@dataclass(frozen=True)
class Piece:
    """한 번에 받아 한 번에 저장하는 단위. `fetch`는 받은 행을 모두 돌려준다."""

    conditions: Mapping[str, object]
    fetch: Fetch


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
    if date is not None:
        date = date.strip()
    options = {"date": date, "mrv": mrv, "mrnev": mrnev, "source": source}
    shared = {
        "countries": codes,
        **{name: value for name, value in options.items() if value is not None},
    }

    def piece(indicator: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, _key: str) -> list[dict[str, Any]]:
            client = worldbank.WorldBankClient(transport=send, limiter=limiter)
            rows = client.data(
                indicator,
                codes,
                date=date,
                mrv=mrv,
                mrnev=mrnev,
                source=source,
                with_source=True,
            )
            # `mrnev`로 부르면 단위 칸이 오지 않거나 비어 온다. 빈 글자로 둬야 같은 행이 된다.
            return [{**row, "unit": "" if row.get("unit") is None else row["unit"]} for row in rows]

        return Piece({"indicator": indicator, **shared}, fetch)

    return Plan(WORLDBANK_DATA, {"indicators": names, **shared}, [piece(name) for name in names])
