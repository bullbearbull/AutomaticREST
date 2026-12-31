"""한국은행 ECOS 프리셋의 9라운드 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.ecos import EcosClient

TEST_KEY = "test-key-1234567890"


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


def _client(transport: FakeTransport) -> EcosClient:
    return EcosClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _search_options(**overrides: Any) -> dict[str, Any]:
    """기본 조건에 덮어쓸 값을 얹는다."""
    options: dict[str, Any] = {
        "stat_code": "722Y001",
        "cycle": "M",
        "start": "202401",
        "end": "202412",
    }
    options.update(overrides)
    return options


@pytest.mark.parametrize(
    "overrides",
    [
        {"stat_code": 722},
        {"stat_code": None},
        {"cycle": 3},
        {"cycle": None},
        {"start": 202401},
        {"end": 202412},
    ],
)
def test_non_text_conditions_raise_value_error(overrides: dict[str, Any]) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).statistic_search(**_search_options(**overrides))
    assert transport.urls == []


def test_non_text_table_and_item_lookup_codes_raise_value_error() -> None:
    transport = FakeTransport([])
    client = _client(transport)
    with pytest.raises(ValueError):
        client.statistic_table_list(102)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        client.statistic_item_list(None)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize(
    "codes",
    [101000, None, [101000, "0101000"], b"0101000", {"0101000": 1}, ("0101000", 2)],
)
def test_non_text_item_codes_raise_value_error(codes: object) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).statistic_search(
            "722Y001",
            "M",
            "202401",
            "202412",
            codes,  # type: ignore[arg-type]
        )
    assert transport.urls == []


@pytest.mark.parametrize(
    ("cycle", "period"),
    [
        ("A", "0000"),
        ("S", "0000S1"),
        ("Q", "0000Q1"),
        ("M", "000001"),
        ("SM", "000001S1"),
    ],
)
def test_year_zero_periods_raise_without_a_request(cycle: str, period: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).statistic_search("722Y001", cycle, period, period)
    assert transport.urls == []
