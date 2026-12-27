"""OpenDART 목록 보고서 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest.catalog import CATALOG
from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets import opendart
from automaticrest.collect.presets.opendart import REPORT_APIS, OpenDartClient
from automaticrest.datasets import Dataset
from automaticrest.load import DataStore, Loaded

TEST_KEY = "test-key-1234567890"
CORP_CODE = "00000001"


@dataclass(frozen=True)
class Sample:
    """한 종류를 대표하는 보고서 API와 가짜 응답."""

    name: str
    report_args: dict[str, str]
    sent: dict[str, str]
    rows: list[dict[str, Any]]
    added: dict[str, str]
    plan_given: dict[str, object]


SAMPLES: dict[str, Sample] = {
    "year": Sample(
        name="stockTotqySttus",
        report_args={"bsns_year": "2024", "reprt_code": "11011"},
        sent={
            "corp_code": CORP_CODE,
            "bsns_year": "2024",
            "reprt_code": "11011",
        },
        rows=[
            {
                "rcept_no": "20250312000123",
                "corp_cls": "Y",
                "corp_code": CORP_CODE,
                "corp_name": "가나다전자",
                "se": "보통주",
                "isu_stock_totqy": "1000000",
                "now_to_isu_stock_totqy": "500000",
                "tesstk_co": "10000",
                "distb_stock_co": "490000",
                "stlm_dt": "2024-12-31",
            }
        ],
        added={"corp_code": CORP_CODE, "bsns_year": "2024", "reprt_code": "11011"},
        plan_given={
            "corp_codes": [CORP_CODE],
            "bsns_years": ["2024"],
            "reprt_code": "11011",
        },
    ),
    "index": Sample(
        name="fnlttSinglIndx",
        report_args={"bsns_year": "2024", "reprt_code": "11011", "idx_cl_code": "M210000"},
        sent={
            "corp_code": CORP_CODE,
            "bsns_year": "2024",
            "reprt_code": "11011",
            "idx_cl_code": "M210000",
        },
        rows=[
            {
                "reprt_code": "11011",
                "bsns_year": "2024",
                "corp_code": CORP_CODE,
                "stock_code": "000001",
                "stlm_dt": "2024-12-31",
                "idx_cl_code": "M210000",
                "idx_cl_nm": "수익성지표",
                "idx_code": "M211000",
                "idx_nm": "영업이익률",
                "idx_val": "0.256",
            }
        ],
        added={
            "corp_code": CORP_CODE,
            "bsns_year": "2024",
            "reprt_code": "11011",
            "idx_cl_code": "M210000",
        },
        plan_given={
            "corp_codes": [CORP_CODE],
            "bsns_years": ["2024"],
            "reprt_code": "11011",
            "idx_cl_code": "M210000",
        },
    ),
    "company": Sample(
        name="majorstock",
        report_args={},
        sent={"corp_code": CORP_CODE},
        rows=[
            {
                "rcept_no": "20250312000124",
                "rcept_dt": "20250312",
                "corp_code": CORP_CODE,
                "corp_name": "가나다전자",
                "report_tp": "변동",
                "repror": "나다라",
                "stkqy": "500000",
                "stkrt": "5.00",
                "report_resn": "의무보고",
            }
        ],
        added={"corp_code": CORP_CODE},
        plan_given={"corp_codes": [CORP_CODE]},
    ),
    "period": Sample(
        name="astInhtrfEtcPtbkOpt",
        report_args={"bgn_de": "20240101", "end_de": "20241231"},
        sent={"corp_code": CORP_CODE, "bgn_de": "20240101", "end_de": "20241231"},
        rows=[
            {
                "list": "유",
                "rcept_no": "20250312000125",
                "corp_cls": "Y",
                "corp_code": CORP_CODE,
                "corp_name": "가나다전자",
                "rp_rsn": "자산양수",
                "ast_inhtrf_prc": "1000000000",
            }
        ],
        added={"corp_code": CORP_CODE, "bgn_de": "20240101", "end_de": "20241231"},
        plan_given={
            "corp_codes": [CORP_CODE],
            "bgn_de": "20240101",
            "end_de": "20241231",
        },
    ),
}


def _json_response(payload: Mapping[str, Any], status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _list_payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"status": "000", "message": "정상", "list": rows}


class FakeTransport:
    """엔드포인트별로 준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Mapping[str, Sequence[tuple[int, bytes]]]) -> None:
        self._responses = {name: list(items) for name, items in responses.items()}
        self.urls: list[str] = []

    def __call__(
        self, url: str, timeout: float, headers: Mapping[str, str] | None = None
    ) -> tuple[int, bytes]:
        self.urls.append(url)
        endpoint = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        queue = self._responses[endpoint]
        if not queue:
            raise AssertionError(f"준비하지 않은 추가 요청: {endpoint}")
        return queue.pop(0)


def _client(transport: FakeTransport) -> OpenDartClient:
    return OpenDartClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _store_piece(
    store: DataStore,
    dataset: Dataset,
    run_id: str,
    rows: list[dict[str, Any]],
    second: int,
) -> Loaded:
    conditions: dict[str, object] = {
        "corp_codes": [CORP_CODE],
        "bgn_de": "20240101",
        "end_de": "20241231",
    }
    piece_conditions: dict[str, object] = {
        "corp_code": CORP_CODE,
        "bgn_de": "20240101",
        "end_de": "20241231",
    }
    store.start_run(dataset, run_id, conditions, 1)
    return store.load_piece(
        dataset,
        run_id,
        0,
        piece_conditions,
        rows,
        collected_at=datetime(2026, 12, 27, tzinfo=timezone.utc).replace(second=second),
    )


def test_the_table_has_68_unique_names_by_kind() -> None:
    assert len(REPORT_APIS) == len(set(REPORT_APIS)) == 68
    counts = Counter(api.kind for api in REPORT_APIS.values())
    assert counts == {"year": 29, "index": 1, "company": 2, "period": 36}


def test_every_name_builds_a_dataset_with_its_title_and_key() -> None:
    keys = {
        "year": ("corp_code", "bsns_year", "reprt_code"),
        "index": ("corp_code", "bsns_year", "reprt_code", "idx_cl_code"),
        "company": ("corp_code",),
        "period": ("corp_code", "rcept_no"),
    }
    for name, api in REPORT_APIS.items():
        collection = CATALOG[f"opendart_{name}"]
        assert collection.dataset.name == f"opendart_{name}"
        assert collection.dataset.connection == opendart.SERVICE
        assert collection.dataset.key == keys[api.kind]
        assert collection.dataset.unique is False
        assert collection.title == api.title


@pytest.mark.parametrize("kind", list(SAMPLES))
def test_report_sends_the_documented_arguments(kind: str) -> None:
    sample = SAMPLES[kind]
    transport = FakeTransport({f"{sample.name}.json": [_json_response(_list_payload(sample.rows))]})
    rows = _client(transport).report(sample.name, CORP_CODE, **sample.report_args)
    assert rows == sample.rows
    assert len(transport.urls) == 1
    url = transport.urls[0]
    assert urllib.parse.urlsplit(url).path == f"/api/{sample.name}.json"
    expected = {"crtfc_key": [TEST_KEY]}
    expected.update({key: [value] for key, value in sample.sent.items()})
    assert _query(url) == expected


@pytest.mark.parametrize("kind", list(SAMPLES))
def test_report_returns_an_empty_list_when_no_data(kind: str) -> None:
    sample = SAMPLES[kind]
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({f"{sample.name}.json": [_json_response(payload)]})
    assert _client(transport).report(sample.name, CORP_CODE, **sample.report_args) == []


@pytest.mark.parametrize("kind", list(SAMPLES))
def test_report_raises_for_an_error_status(kind: str) -> None:
    sample = SAMPLES[kind]
    payload = {"status": "010", "message": f"등록되지 않은 키입니다. {TEST_KEY}"}
    transport = FakeTransport({f"{sample.name}.json": [_json_response(payload)]})
    with pytest.raises(ApiError) as info:
        _client(transport).report(sample.name, CORP_CODE, **sample.report_args)
    assert info.value.code == "010"
    assert TEST_KEY not in str(info.value)
    assert "****" in str(info.value)


@pytest.mark.parametrize("kind", list(SAMPLES))
def test_report_masks_the_key_in_rows(kind: str) -> None:
    sample = SAMPLES[kind]
    echoed = [dict(sample.rows[0], note=f"돌려준 값 {TEST_KEY}")]
    transport = FakeTransport({f"{sample.name}.json": [_json_response(_list_payload(echoed))]})
    rows = _client(transport).report(sample.name, CORP_CODE, **sample.report_args)
    shown = json.dumps(rows, ensure_ascii=False)
    assert TEST_KEY not in shown
    assert "****" in shown


def test_report_raises_limit_exceeded_for_020() -> None:
    sample = SAMPLES["year"]
    payload = {"status": "020", "message": "요청 제한을 초과하였습니다."}
    transport = FakeTransport({f"{sample.name}.json": [_json_response(payload)]})
    with pytest.raises(ApiLimitExceeded) as info:
        _client(transport).report(sample.name, CORP_CODE, **sample.report_args)
    assert info.value.code == "020"


def test_report_refuses_a_name_not_in_the_table() -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).report("notInTable", CORP_CODE)
    assert transport.urls == []
    assert "notInTable" not in str(info.value)


@pytest.mark.parametrize(
    ("name", "arguments", "wrong"),
    [
        ("stockTotqySttus", {"bsns_year": "202", "reprt_code": "11011"}, "202"),
        ("stockTotqySttus", {"bsns_year": "2024", "reprt_code": "99999"}, "99999"),
        ("stockTotqySttus", {}, ""),
        (
            "fnlttSinglIndx",
            {"bsns_year": "2024", "reprt_code": "11011", "idx_cl_code": "M999999"},
            "M999999",
        ),
        (
            "fnlttSinglIndx",
            {"bsns_year": "2024", "reprt_code": "11011"},
            "",
        ),
        ("astInhtrfEtcPtbkOpt", {"bgn_de": "2024010", "end_de": "20241231"}, "2024010"),
        ("astInhtrfEtcPtbkOpt", {"bgn_de": "20240101", "end_de": "20231231"}, "20231231"),
    ],
)
def test_report_refuses_bad_arguments_before_sending(
    name: str, arguments: dict[str, str], wrong: str
) -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).report(name, CORP_CODE, **arguments)
    assert transport.urls == []
    if wrong:
        assert wrong not in str(info.value)


@pytest.mark.parametrize("kind", list(SAMPLES))
def test_catalog_adds_the_request_values_to_each_kind(kind: str) -> None:
    sample = SAMPLES[kind]
    bare = [
        {key: value for key, value in row.items() if key not in sample.added} for row in sample.rows
    ]
    transport = FakeTransport({f"{sample.name}.json": [_json_response(_list_payload(bare))]})
    plan = CATALOG[f"opendart_{sample.name}"].plan(sample.plan_given)
    rows = plan.pieces[0].fetch(transport, RateLimiter(0.0), TEST_KEY)
    assert len(rows) == len(bare)
    for row in rows:
        for column, value in sample.added.items():
            assert row[column] == value


def test_period_dataset_uses_one_piece_per_company() -> None:
    plan = CATALOG["opendart_astInhtrfEtcPtbkOpt"].plan(
        {
            "corp_codes": [CORP_CODE, "00000002"],
            "bgn_de": "20240101",
            "end_de": "20241231",
        }
    )
    assert [piece.conditions for piece in plan.pieces] == [
        {
            "corp_code": CORP_CODE,
            "bgn_de": "20240101",
            "end_de": "20241231",
        },
        {
            "corp_code": "00000002",
            "bgn_de": "20240101",
            "end_de": "20241231",
        },
    ]


def test_catalog_refuses_bad_period_dates_before_any_request() -> None:
    collection = CATALOG["opendart_astInhtrfEtcPtbkOpt"]
    with pytest.raises(ValueError):
        collection.plan({"corp_codes": [CORP_CODE], "bgn_de": "20241231", "end_de": "20240101"})
    with pytest.raises(ValueError):
        collection.plan({"corp_codes": [CORP_CODE], "bgn_de": "20240231", "end_de": "20240301"})


def test_fetching_the_same_period_twice_keeps_one_set_of_rows(tmp_path: Path) -> None:
    dataset = CATALOG["opendart_astInhtrfEtcPtbkOpt"].dataset
    rows = [
        {"rcept_no": "20240101000001", "rp_rsn": "첫째", "corp_code": CORP_CODE},
        {"rcept_no": "20240101000002", "rp_rsn": "둘째", "corp_code": CORP_CODE},
    ]
    store = DataStore(tmp_path / "data.sqlite3")
    first = _store_piece(store, dataset, "run-1", rows, 1)
    assert first == Loaded(received=2, added=2)
    second = _store_piece(store, dataset, "run-2", rows, 2)
    assert second == Loaded(received=2, unchanged=2)
    assert [row["rcept_no"] for row in store.rows(dataset)] == [
        "20240101000001",
        "20240101000002",
    ]


def test_period_rows_outside_a_new_fetch_are_not_removed(tmp_path: Path) -> None:
    dataset = CATALOG["opendart_astInhtrfEtcPtbkOpt"].dataset
    first_rows = [
        {"rcept_no": "20240101000001", "rp_rsn": "첫째", "corp_code": CORP_CODE},
        {"rcept_no": "20240101000002", "rp_rsn": "둘째", "corp_code": CORP_CODE},
    ]
    second_rows = [
        {"rcept_no": "20240101000002", "rp_rsn": "고친 둘째", "corp_code": CORP_CODE},
        {"rcept_no": "20240101000003", "rp_rsn": "셋째", "corp_code": CORP_CODE},
    ]
    store = DataStore(tmp_path / "data.sqlite3")
    _store_piece(store, dataset, "run-1", first_rows, 1)
    loaded = _store_piece(store, dataset, "run-2", second_rows, 2)
    assert loaded == Loaded(received=2, added=1, changed=1)
    found = store.rows(dataset)
    assert [row["rcept_no"] for row in found] == [
        "20240101000001",
        "20240101000002",
        "20240101000003",
    ]
    assert [row["rp_rsn"] for row in found] == ["첫째", "고친 둘째", "셋째"]
