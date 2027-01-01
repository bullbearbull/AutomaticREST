"""한국은행 ECOS·KOSIS 프리셋의 10라운드 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.ecos import EcosClient
from automaticrest.collect.presets.kosis import KosisClient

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


def _body(payload: Any) -> tuple[int, bytes]:
    return 200, json.dumps(payload).encode()


def _search(transport: FakeTransport) -> list[dict[str, Any]]:
    client = EcosClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))
    return client.statistic_search("가상표", "M", "202401", "202412")


@pytest.mark.parametrize("timeout", [0, -1.5, float("nan"), float("inf"), True, "30"])
def test_ecos_a_bad_timeout_is_rejected_before_any_request(timeout: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError, match="timeout"):
        EcosClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0), timeout=timeout)
    assert transport.urls == []


def test_kosis_an_xml_error_with_a_doctype_is_not_expanded() -> None:
    body = (
        b'<?xml version="1.0" encoding="UTF-8" ?>'
        b'<!DOCTYPE error [<!ENTITY code "30">]>'
        b"<error><err>&code;</err><errMsg>sample</errMsg></error>"
    )
    transport = FakeTransport([(200, body)])
    client = KosisClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as info:
        client.search("가상검색어")
    assert info.value.code == "invalid-response"


def test_ecos_a_negative_total_count_does_not_end_paging() -> None:
    rows = [{"DATA_VALUE": str(number)} for number in range(1000)]
    transport = FakeTransport([_body({"StatisticSearch": {"list_total_count": -1, "row": rows}})])
    with pytest.raises(ApiError) as info:
        _search(transport)
    assert info.value.code == "invalid-response"
    assert len(transport.urls) == 1
