"""KOSIS 프리셋의 추가 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiLimitExceeded, RateLimiter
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


def _data(client: KosisClient) -> list[dict[str, Any]]:
    return client.statistics_data(
        "101",
        "DT_EXAMPLE",
        itm_id="T10",
        obj_l1="ALL",
        prd_se="Y",
        start="2020",
        end="2023",
    )


@pytest.mark.parametrize("timeout", [0, -1.5, float("nan"), float("inf"), True, "30"])
def test_a_bad_timeout_is_rejected_before_any_request(timeout: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        KosisClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0), timeout=timeout)
    assert transport.urls == []


def test_a_namespaced_xml_error_envelope_keeps_its_code() -> None:
    body = (
        '<error xmlns="http://example.invalid/kosis">'
        "<err>40</err><errMsg>호출 한도를 넘었습니다.</errMsg></error>"
    ).encode()
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiLimitExceeded) as info:
        _data(_client(transport))
    assert info.value.code == "40"
