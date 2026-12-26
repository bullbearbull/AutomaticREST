"""OpenDART 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.opendart import OpenDartClient

TEST_KEY = "test-key-1234567890"


class FakeTransport:
    """엔드포인트별로 준비한 응답을 순서대로 돌려준다."""

    def __init__(self, responses: Mapping[str, Sequence[tuple[int, bytes]]]) -> None:
        self._responses = {name: list(items) for name, items in responses.items()}

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        endpoint = url.rsplit("/", 1)[-1].split("?", 1)[0]
        return self._responses[endpoint].pop(0)


def _json_response(payload: Mapping[str, Any], status: int = 200) -> tuple[int, bytes]:
    import json

    return status, json.dumps(payload, ensure_ascii=False).encode()


def _client(transport: FakeTransport) -> OpenDartClient:
    return OpenDartClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def test_disclosures_keeps_a_single_list_object() -> None:
    disclosure = {
        "corp_code": "00000001",
        "corp_name": "가나다전자",
        "report_nm": "사업보고서 (2024.12)",
        "rcept_no": "20250312000123",
    }
    payload = {
        "status": "000",
        "message": "정상",
        "page_no": 1,
        "total_page": 1,
        "list": disclosure,
    }
    transport = FakeTransport({"list.json": [_json_response(payload)]})

    rows = _client(transport).disclosures(corp_code="00000001")

    assert rows == [disclosure]


def test_corp_codes_does_not_treat_an_http_error_as_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"corpCode.xml": [_json_response(payload, status=500)]})
    client = _client(transport)

    with pytest.raises(ApiError) as info:
        client.corp_codes()

    assert info.value.status == 500
    assert info.value.code == "013"
