"""데이터셋 조건 계획의 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import socket

import pytest

from automaticrest.catalog import CATALOG


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def test_fred_observation_deduplicates_series_ids_case_insensitively() -> None:
    plan = CATALOG["fred_observation"].plan({"series_ids": ["GDP", "gdp", "Gdp"]})
    assert [piece.conditions["series_id"] for piece in plan.pieces] == ["GDP"]


@pytest.mark.parametrize(
    "given",
    [
        {"bgn_de": "20240230"},
        {"end_de": "20241301"},
        {"bgn_de": "20241231", "end_de": "20240101"},
    ],
)
def test_opendart_disclosure_refuses_bad_dates(given: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        CATALOG["opendart_disclosure"].plan(given)
