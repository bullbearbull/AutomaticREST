"""데이터셋 목록 테스트 — 조건 확인, 조각 나누기, 저장까지 돌렸을 때의 행."""

from __future__ import annotations

import json
import socket
from collections import Counter

import pytest

from automaticrest import outbound
from automaticrest.catalog import CATALOG, Condition
from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets import krx
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.load import DataStore, Loaded
from automaticrest.runner import collect
from tests.fake_apis import FakeApis

KEY = "abcdefghij0123456789abcdefghij01"

#: 함께 줘야 하는 조건.
TOGETHER = {
    ("fred_observation", "aggregation_method"): ["frequency"],
    ("kosis_statistic", "start"): ["end"],
    ("kosis_statistic", "end"): ["start"],
    ("opendart_disclosure", "end_de"): ["bgn_de"],
}


@pytest.fixture(autouse=True)
def fake_services(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """아홉 서비스의 대역을 끼우고, 키를 환경 변수로 준다. 연결은 `_enable`로 켠다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.setenv(connection.key_env, KEY)
    return fake


def _needed(dataset: str) -> dict[str, object]:
    return {item.name: item.example for item in CATALOG[dataset].conditions if item.required}


def _enable(dataset: str) -> None:
    ConnectionStore().enable(CATALOG[dataset].dataset.connection)


def _collect(dataset: str, given: dict[str, object]) -> Loaded:
    _enable(dataset)
    return collect(CATALOG[dataset].plan(given), limiter=RateLimiter(0.0)).loaded


def _rows(dataset: str) -> list[dict[str, str | None]]:
    return DataStore().rows(CATALOG[dataset].dataset)


def test_the_catalog_covers_every_preset() -> None:
    counts = Counter(found.dataset.connection for found in CATALOG.values())
    assert counts == {
        "data.go.kr": 2,
        "ecos": 4,
        "finlife": 2,
        "fred": 2,
        "kosis": 3,
        "krx": len(krx.APIS),
        "law": 5,
        "opendart": 4,
        "worldbank": 3,
    }
    # SQLite는 표 이름의 대소문자를 가리지 않는다.
    assert len({name.lower() for name in CATALOG}) == len(CATALOG)


@pytest.mark.parametrize("dataset", list(CATALOG))
def test_every_example_is_accepted(dataset: str, fake_services: FakeApis) -> None:
    found = CATALOG[dataset]
    examples = {item.name: item.example for item in found.conditions}
    for item in found.conditions:
        extra = [item.name, *TOGETHER.get((dataset, item.name), [])]
        given = {**_needed(dataset), **{name: examples[name] for name in extra}}
        assert found.plan(given).pieces
    assert fake_services.requests == []


@pytest.mark.parametrize("dataset", list(CATALOG))
def test_collecting_twice_adds_nothing_the_second_time(dataset: str) -> None:
    first = _collect(dataset, _needed(dataset))
    assert first.received > 0
    assert first.added == first.received
    rows = _rows(dataset)
    assert len(rows) == first.received
    assert _collect(dataset, _needed(dataset)) == Loaded(first.received, unchanged=first.received)
    assert _rows(dataset) == rows


@pytest.mark.parametrize("dataset", list(CATALOG))
def test_the_recorded_conditions_make_the_same_plan(dataset: str) -> None:
    found = CATALOG[dataset]
    plan = found.plan(_needed(dataset))
    _enable(dataset)
    collect(plan, limiter=RateLimiter(0.0))
    (record,) = DataStore().runs(1)
    again = found.plan(record.conditions)
    assert again.conditions == plan.conditions == record.conditions
    assert [piece.conditions for piece in again.pieces] == [
        piece.conditions for piece in plan.pieces
    ]


@pytest.mark.parametrize("dataset", list(CATALOG))
def test_missing_and_unknown_conditions_are_refused(dataset: str) -> None:
    needed = _needed(dataset)
    for name in needed:
        with pytest.raises(ValueError, match=f"{name} 조건이 필요합니다"):
            CATALOG[dataset].plan({key: needed[key] for key in needed if key != name})
    with pytest.raises(ValueError, match="조건"):
        CATALOG[dataset].plan({**needed, "secret_value": "secret_value"})


@pytest.mark.parametrize(
    ("dataset", "given"),
    [
        ("apt_trade", {"lawd_cds": ["1111"], "deal_ymds": ["202412"]}),
        ("apt_trade", {"lawd_cds": ["11110"], "deal_ymds": ["202413"]}),
        ("kma_village_forecast", {"base_date": "20261224", "base_time": "0501", "nx": 1, "ny": 1}),
        (
            "kma_village_forecast",
            {"base_date": "20261224", "base_time": "0500", "nx": "x", "ny": 1},
        ),
        ("ecos_statistic", {"stat_code": "A", "cycle": "M", "start": "2024", "end": "202412"}),
        ("finlife_product", {"service": "loan"}),
        ("finlife_product", {"service": "depositProductsSearch", "groups": ["1"]}),
        ("fred_observation", {"series_ids": ["GDP"], "start": "2024-13-01"}),
        ("fred_observation", {"series_ids": [], "start": "2024-01-01"}),
        ("fred_series", {"text": "gdp", "max_rows": 0}),
        ("krx_idx_krx_dd_trd", {"start": "20241207", "end": "20241208"}),
        ("krx_idx_krx_dd_trd", {"start": "20241206", "end": "20241202"}),
        ("krx_idx_krx_dd_trd", {"start": "20200101", "end": "20241202"}),
        ("law_law", {"filters": ["org"]}),
        ("law_law", {"filters": ["OC=me"]}),
        ("law_law", {"search_scope": 3}),
        ("opendart_company", {"corp_codes": ["126380"]}),
        ("worldbank_data", {"indicators": ["SP.POP.TOTL"], "date": "2024", "mrv": 1}),
    ],
)
def test_wrong_conditions_are_refused_before_any_request(
    dataset: str, given: dict[str, object], fake_services: FakeApis
) -> None:
    with pytest.raises(ValueError):
        CATALOG[dataset].plan(given)
    assert fake_services.requests == []


def test_a_condition_does_not_repeat_the_wrong_value() -> None:
    conditions = [
        Condition("a", "글", "1", number=True),
        Condition("a", "글", "1", pattern=r"\d"),
        Condition("a", "글", "1", choices=("1", "2")),
    ]
    for condition in conditions:
        with pytest.raises(ValueError) as info:
            condition.read("secret")
        assert "secret" not in str(info.value)
    for value in (True, 1.5, None, [1]):
        with pytest.raises(ValueError):
            conditions[0].read(value)


def test_each_region_and_month_is_a_piece() -> None:
    plan = CATALOG["apt_trade"].plan(
        {"lawd_cds": ["11110", "11140", "11110"], "deal_ymds": ["202411", "202412"]}
    )
    assert [tuple(piece.conditions.values()) for piece in plan.pieces] == [
        ("11110", "202411"),
        ("11110", "202412"),
        ("11140", "202411"),
        ("11140", "202412"),
    ]


def test_equal_trades_are_all_kept() -> None:
    _collect("apt_trade", {"lawd_cds": ["11110"], "deal_ymds": ["202412"]})
    first, second = _rows("apt_trade")
    assert first == second
    assert (first["lawd_cd"], first["deal_ymd"]) == ("11110", "202412")


def test_weekends_are_skipped_and_every_day_is_a_piece() -> None:
    plan = CATALOG["krx_idx_krx_dd_trd"].plan({"start": "20241206", "end": "20241209"})
    assert [piece.conditions for piece in plan.pieces] == [
        {"date": "20241206"},
        {"date": "20241209"},
    ]


def test_each_unit_and_frequency_of_a_series_is_kept_apart() -> None:
    _collect("fred_observation", {"series_ids": ["GDP"]})
    _collect("fred_observation", {"series_ids": ["GDP"], "units": "pc1"})
    _collect("fred_observation", {"series_ids": ["GDP"], "frequency": "a"})
    found = {
        (row["units"], row["frequency"], row["aggregation_method"])
        for row in _rows("fred_observation")
    }
    assert found == {("lin", "", ""), ("pc1", "", ""), ("lin", "a", "avg")}
    assert "realtime_start" not in _rows("fred_observation")[0]


def test_empty_classes_are_filled_so_the_row_has_a_key() -> None:
    _collect("ecos_statistic", _needed("ecos_statistic"))
    _collect("kosis_statistic", _needed("kosis_statistic"))
    assert _rows("ecos_statistic")[0]["ITEM_CODE2"] == ""
    assert _rows("kosis_statistic")[0]["C2"] == ""


def test_values_that_belong_to_the_search_are_left_out() -> None:
    _collect("kosis_search", {"keyword": "인구"})
    _collect("law_law", {"query": "자동차"})
    assert not {"QUERY", "STAT_DB_CNT"} & set(_rows("kosis_search")[0])
    assert "id" not in _rows("law_law")[0]


def test_every_group_of_a_finlife_service_is_a_piece() -> None:
    plan = CATALOG["finlife_product"].plan({"service": "depositProductsSearch"})
    groups = [piece.conditions["group"] for piece in plan.pieces]
    assert len(groups) == len(set(groups)) > 1


def test_the_key_is_not_in_the_recorded_conditions() -> None:
    plan = CATALOG["fred_series"].plan({"text": f"gdp {KEY}"})
    _enable("fred_series")
    with pytest.raises(ValueError, match="API 키") as info:
        collect(plan, limiter=RateLimiter(0.0))
    assert KEY not in str(info.value)
    assert DataStore().runs(10) == []
    assert KEY in json.dumps(plan.conditions)
