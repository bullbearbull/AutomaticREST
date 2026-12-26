"""KOSIS 프리셋의 추가 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.kosis import KosisClient

TEST_KEY = "test-key-1234567890"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> KosisClient:
    return KosisClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _data(client: KosisClient, **overrides: Any) -> list[dict[str, Any]]:
    options: dict[str, Any] = {
        "org_id": "101",
        "tbl_id": "DT_1IN1502",
        "itm_id": "T10",
        "obj_l1": "ALL",
        "prd_se": "Y",
        "start": "2020",
        "end": "2023",
    }
    options.update(overrides)
    return client.statistics_data(**options)


def test_a_message_object_is_not_a_row() -> None:
    transport = FakeTransport([_json({"message": "오류"})])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))
    assert info.value.code == "invalid-response"


def test_a_no_data_error_inside_a_list_returns_an_empty_list() -> None:
    transport = FakeTransport([_json([{"err": "30", "errMsg": "조회 결과가 없습니다."}])])
    assert _data(_client(transport)) == []


def test_an_error_inside_a_list_raises_with_its_code() -> None:
    transport = FakeTransport([_json([{"err": "11", "errMsg": "인증키 오류"}])])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))
    assert info.value.code == "11"


def test_an_error_inside_a_list_keeps_its_code_on_http_error() -> None:
    transport = FakeTransport([_json([{"err": "11", "errMsg": "인증키 오류"}], status=500)])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))
    assert info.value.code == "11"
    assert info.value.status == 500


@pytest.mark.parametrize(
    ("period", "start", "end"),
    [
        ("Y", "0000", "2023"),
        ("F", "0000", "2020"),
        ("M", "000001", "202312"),
        ("Q", "000001", "202304"),
        ("H", "000001", "202302"),
        ("S", "000001", "202302"),
        ("IR", "0000", "2023"),
        ("IR", "000001", "202312"),
    ],
)
def test_year_zero_periods_raise_without_a_request(period: str, start: str, end: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _data(_client(transport), prd_se=period, start=start, end=end)
    assert transport.urls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"org_id": 101},
        {"tbl_id": 12345},
        {"itm_id": 10},
        {"itm_id": [10, 20]},
        {"obj_l1": [11, 21]},
        {"obj_ls": 123},
        {"obj_ls": [1, 2]},
        {"prd_se": 2023},
        {"start": 2020, "end": 2023},
    ],
)
def test_non_string_codes_and_periods_raise_value_error(overrides: dict[str, Any]) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _data(_client(transport), **overrides)
    assert transport.urls == []


def test_non_string_list_and_search_inputs_raise_value_error() -> None:
    transport = FakeTransport([])
    client = _client(transport)
    with pytest.raises(ValueError):
        client.statistics_list("MT_ZTITLE", None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        client.search(123)  # type: ignore[arg-type]
    assert transport.urls == []


def test_a_bad_period_message_does_not_repeat_the_value() -> None:
    client = _client(FakeTransport([]))
    with pytest.raises(ValueError) as info:
        _data(client, prd_se="M", start="2024-13", end="202412")
    assert "2024-13" not in str(info.value)


def test_normal_rows_still_pass() -> None:
    rows = [{"ORG_ID": "101", "DT": "-"}, {"ORG_ID": "101", "DT": ""}]
    transport = FakeTransport([_json(rows)])
    assert _data(_client(transport)) == rows
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(transport.urls[0]).query)
    assert query["startPrdDe"] == ["2020"]
