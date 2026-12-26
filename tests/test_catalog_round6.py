"""OpenDART 공시 목록의 기간 나누기 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import socket
import urllib.parse

import pytest

from automaticrest import outbound
from automaticrest.catalog import CATALOG
from automaticrest.collect.client import RateLimiter
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.runner import collect
from tests.fake_apis import FakeApis

KEY = "abcdefghij0123456789abcdefghij01"


@pytest.fixture(autouse=True)
def fake_services(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """모든 서비스의 대역을 끼우고, 키를 환경 변수로 준다. 연결은 테스트가 켠다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.setenv(connection.key_env, KEY)
    return fake


def test_a_range_over_three_months_without_a_company_is_cut_into_pieces() -> None:
    plan = CATALOG["opendart_disclosure"].plan({"bgn_de": "20240101", "end_de": "20241231"})
    assert [piece.conditions for piece in plan.pieces] == [
        {"bgn_de": "20240101", "end_de": "20240331"},
        {"bgn_de": "20240401", "end_de": "20240630"},
        {"bgn_de": "20240701", "end_de": "20240930"},
        {"bgn_de": "20241001", "end_de": "20241231"},
    ]


def test_a_range_that_ends_inside_a_month_is_cut_at_the_month_ends() -> None:
    plan = CATALOG["opendart_disclosure"].plan({"bgn_de": "20241130", "end_de": "20250301"})
    assert [piece.conditions for piece in plan.pieces] == [
        {"bgn_de": "20241130", "end_de": "20250227"},
        {"bgn_de": "20250228", "end_de": "20250301"},
    ]


def test_a_range_of_three_months_stays_one_piece() -> None:
    given = {"bgn_de": "20240101", "end_de": "20240331"}
    plan = CATALOG["opendart_disclosure"].plan(given)
    assert [piece.conditions for piece in plan.pieces] == [given]


def test_a_range_with_a_company_stays_one_piece() -> None:
    given = {"corp_code": "00126380", "bgn_de": "20240101", "end_de": "20241231"}
    plan = CATALOG["opendart_disclosure"].plan(given)
    assert [piece.conditions for piece in plan.pieces] == [given]


def test_each_piece_asks_for_its_own_range(fake_services: FakeApis) -> None:
    ConnectionStore().enable("opendart")
    plan = CATALOG["opendart_disclosure"].plan({"bgn_de": "20240101", "end_de": "20241231"})
    loaded = collect(plan, limiter=RateLimiter(0.0)).loaded
    asked = [
        (query["bgn_de"][0], query["end_de"][0])
        for query in (
            urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
            for request in fake_services.requests
        )
    ]
    assert asked == [
        ("20240101", "20240331"),
        ("20240401", "20240630"),
        ("20240701", "20240930"),
        ("20241001", "20241231"),
    ]
    assert loaded.received == 4
    assert loaded.added == 1
