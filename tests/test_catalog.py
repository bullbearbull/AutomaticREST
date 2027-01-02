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
from tests import fake_apis
from tests.fake_apis import FakeApis

KEY = "abcdefghij0123456789abcdefghij01"
CONTACT = "someone@example.com"

#: 함께 줘야 하는 조건.
TOGETHER = {
    ("fred_observation", "aggregation_method"): ["frequency"],
    ("kosis_statistic", "start"): ["end"],
    ("kosis_statistic", "end"): ["start"],
    ("opendart_disclosure", "end_de"): ["bgn_de"],
}
#: 함께 줄 수 없어 예에서 빼야 하는 조건.
INSTEAD_OF = {
    ("kosis_statistic", "start"): "latest",
    ("kosis_statistic", "end"): "latest",
}


#: 기간을 뺀 KOSIS 통계표의 조건.
KOSIS_TABLE: dict[str, object] = {
    "org_id": "101",
    "tbl_id": "DT_1IN1502",
    "itm_ids": ["T100"],
    "obj_l1": ["00"],
    "prd_se": "Y",
}


@pytest.fixture(autouse=True)
def fake_services(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """모든 서비스의 대역을 끼우고, 키를 환경 변수로 준다. 연결은 `_enable`로 켠다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            key = CONTACT if connection.key_label == "연락처" else KEY
            monkeypatch.setenv(connection.key_env, key)
    return fake


def _needed(dataset: str) -> dict[str, object]:
    return {item.name: item.example for item in CATALOG[dataset].example}


def _enable(dataset: str) -> None:
    for name in CATALOG[dataset].dataset.connections:
        ConnectionStore().enable(name)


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
        "edinet": 2,
        "edinet_dl": 1,
        "finlife": 2,
        "fred": 2,
        "kosis": 3,
        "krx": len(krx.APIS),
        "law": 6,
        "openfiscal": 6,
        "opendart": 100,
        "sec": 5,
        "sec_www": 1,
        "twse": 5,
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
        given.pop(INSTEAD_OF.get((dataset, item.name), ""), None)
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
    for name in [item.name for item in CATALOG[dataset].conditions if item.required]:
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
        ("edinet_document", {"start": "20240625"}),
        ("edinet_document", {"start": "2024-06-31"}),
        ("edinet_document", {"start": "2024-06-25", "end": "2024-06-24"}),
        ("edinet_document", {"start": "2023-06-25", "end": "2024-06-25"}),
        ("edinet_document", {"start": "2024-06-25", "edinet_codes": ["7203"]}),
        ("edinet_document", {"start": "2024-06-25", "doc_types": ["annual"]}),
        ("edinet_value", {"doc_ids": ["../S100T"]}),
        ("edinet_value", {"doc_ids": ["S100TR7I"], "elements": ["NetSales"]}),
        ("finlife_product", {"service": "loan"}),
        ("finlife_product", {"service": "depositProductsSearch", "groups": ["1"]}),
        ("fred_observation", {"series_ids": ["GDP"], "start": "2024-13-01"}),
        ("fred_observation", {"series_ids": [], "start": "2024-01-01"}),
        ("fred_series", {"text": "gdp", "max_rows": 0}),
        ("kosis_statistic", KOSIS_TABLE),
        ("kosis_statistic", {**KOSIS_TABLE, "interval": 1}),
        ("kosis_statistic", {**KOSIS_TABLE, "start": "2020"}),
        ("kosis_statistic", {**KOSIS_TABLE, "start": "2020", "end": "2024", "latest": 3}),
        ("krx_idx_krx_dd_trd", {"start": "20241207", "end": "20241208"}),
        ("krx_idx_krx_dd_trd", {"start": "20241206", "end": "20241202"}),
        ("krx_idx_krx_dd_trd", {"start": "20200101", "end": "20241202"}),
        ("law_law", {"filters": ["org"]}),
        ("law_law", {"filters": ["OC=me"]}),
        ("law_law", {"search_scope": 3}),
        ("law_prec", {"search_scope": 4}),
        ("opendart_company", {"corp_codes": ["126380"]}),
        ("sec_company", {"ciks": ["AAPL"]}),
        ("sec_filing", {"ciks": ["320193"], "start": "2024-13-01"}),
        ("sec_filing", {"ciks": ["320193"], "start": "2024-12-31", "end": "2024-01-01"}),
        ("sec_filing", {"ciks": ["320193"], "forms": [" "]}),
        ("sec_fact", {"ciks": ["320193"], "concepts": ["Assets"]}),
        ("sec_frame", {"concepts": ["us-gaap/Assets"], "periods": ["2023"]}),
        ("sec_frame", {"concepts": ["us-gaap/Assets"], "periods": ["CY2023"], "unit": "../x"}),
        ("twse_income_statement", {"industries": ["bank"]}),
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


def test_each_company_and_concept_is_a_piece() -> None:
    concepts = ["us-gaap/Assets", "us-gaap/Liabilities"]
    given = {"ciks": ["320193", "0000320193", "19617"], "concepts": concepts}
    assert [piece.conditions for piece in CATALOG["sec_fact"].plan(given).pieces] == [
        {"cik": cik, "concept": name} for cik in ("0000320193", "0000019617") for name in concepts
    ]


def test_one_concept_replaces_the_rows_of_that_concept() -> None:
    assert _collect("sec_fact", {"ciks": ["320193"]}) == Loaded(2, added=2)
    given: dict[str, object] = {"ciks": ["320193"], "concepts": ["us-gaap/Assets"]}
    assert _collect("sec_fact", given).added == 0
    assert len(_rows("sec_fact")) == 2


def test_a_new_ticker_replaces_the_old_one_of_that_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def listed(*rows: list[object]) -> None:
        body = json.dumps({"fields": ["cik", "name", "ticker"], "data": list(rows)}).encode()
        monkeypatch.setitem(fake_apis._ROWS, "www.sec.gov", lambda _path, _query, _note: body)

    listed([1, "하나", "OLD"], [2, "둘", "TWO"], [2, "둘", "TWO-PA"])
    assert _collect("sec_ticker", {}) == Loaded(3, added=3)
    listed([1, "하나", "NEW"])
    assert _collect("sec_ticker", {}) == Loaded(1, changed=1)
    # 목록에서 빠진 회사는 지우지 않는다.
    assert [row["ticker"] for row in _rows("sec_ticker")] == ["NEW", "TWO", "TWO-PA"]


def test_every_day_of_the_period_is_a_piece() -> None:
    given = {"start": "2024-06-28", "end": "2024-07-01", "doc_types": ["120", "120"]}
    assert [piece.conditions for piece in CATALOG["edinet_document"].plan(given).pieces] == [
        {"date": day, "doc_types": ["120"]}
        for day in ("2024-06-28", "2024-06-29", "2024-06-30", "2024-07-01")
    ]


def test_one_element_replaces_the_rows_of_that_element() -> None:
    assert _collect("edinet_value", {"doc_ids": ["S100TR7I"]}) == Loaded(3, added=3)
    given: dict[str, object] = {"doc_ids": ["S100TR7I"], "elements": ["jppfs_cor:Assets"]}
    assert _collect("edinet_value", given) == Loaded(3, unchanged=3)
    given["elements"] = ["jppfs_cor:NetSales"]
    assert _collect("edinet_value", given) == Loaded(0)
    assert len(_rows("edinet_value")) == 3


def test_every_industry_of_a_twse_statement_is_a_piece() -> None:
    plan = CATALOG["twse_balance_sheet"].plan({})
    industries = [piece.conditions["industry"] for piece in plan.pieces]
    assert industries == ["ci", "basi", "bd", "fh", "ins", "mim"]
    assert _collect("twse_balance_sheet", {"industries": ["fh", "fh"]}) == Loaded(1, added=1)
    assert [row["industry"] for row in _rows("twse_balance_sheet")] == ["fh"]


def test_the_day_of_the_twse_report_is_left_out() -> None:
    for dataset in ("twse_company", "twse_income_statement", "twse_announcement"):
        _collect(dataset, {})
        assert "出表日期" not in _rows(dataset)[0]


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


def test_the_last_values_of_a_worldbank_indicator_are_the_same_rows(
    fake_services: FakeApis,
) -> None:
    population = {"indicators": ["SP.POP.TOTL"], "countries": ["KOR"]}
    _collect("worldbank_data", {**population, "date": "2024"})
    saved = _rows("worldbank_data")
    assert saved[0]["source_id"] == "2"
    assert saved[0]["unit"] == ""
    # `mrnev`의 응답에는 출처와 단위 칸이 없다.
    for given in ({"mrnev": 1}, {"mrnev": 1, "source": 2}, {"mrv": 1}):
        assert _collect("worldbank_data", {**population, **given}) == Loaded(1, unchanged=1)
    assert _rows("worldbank_data") == saved


def test_the_last_values_of_an_indicator_can_be_the_first_rows() -> None:
    population = {"indicators": ["SP.POP.TOTL"], "countries": ["KOR"]}
    assert _collect("worldbank_data", {**population, "mrnev": 1}) == Loaded(1, added=1)
    assert _rows("worldbank_data")[0]["unit"] == ""
    assert _collect("worldbank_data", {**population, "date": "2024"}) == Loaded(1, unchanged=1)


def test_the_unit_of_an_indicator_is_kept() -> None:
    row = {"indicator": {"id": "A"}, "country": {"id": "KR"}, "date": "2024", "unit": "%"}
    body = json.dumps([{"pages": 1, "sourceid": "2"}, [row]]).encode()
    (piece,) = CATALOG["worldbank_data"].plan({"indicators": ["A"]}).pieces
    (received,) = piece.fetch(lambda _url, _timeout, _headers=None: (200, body), RateLimiter(0), "")
    assert received["unit"] == "%"


def test_an_indicator_code_can_be_in_several_sources() -> None:
    # 코드가 같은 지표가 두 출처에 있고, 한 출처 안에서도 주제가 다른 행이 둘이다.
    assert _collect("worldbank_indicator", {}) == Loaded(5, added=5)
    saved = _rows("worldbank_indicator")
    assert [(row["id"], row["source_id"], row["topics"]) for row in saved] == [
        ("CoCA_fexp", "88", ""),
        ("CoCA_fexp", "88", "Health"),
        ("CoCA_fexp", "93", ""),
        ("NO.SOURCE", "", ""),
        ("SP.POP.TOTL", "2", "Health"),
    ]
    again: list[tuple[dict[str, object], int]] = [({"source": 88}, 2), ({"source": 93}, 1), ({}, 5)]
    for given, count in again:
        assert _collect("worldbank_indicator", given) == Loaded(count, unchanged=count)
    assert _rows("worldbank_indicator") == saved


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
