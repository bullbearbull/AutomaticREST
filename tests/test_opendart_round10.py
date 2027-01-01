"""OpenDART 프리셋 10차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import pytest

from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets.opendart import OpenDartClient

TEST_KEY = "test-key-1234567890"


def _client(status: int, body: bytes) -> OpenDartClient:
    return OpenDartClient(
        TEST_KEY,
        transport=lambda _url, _timeout: (status, body),
        limiter=RateLimiter(0.0),
    )


def test_non_200_xml_limit_error_is_parsed_for_json_endpoints() -> None:
    """비-200 XML 요청 제한 응답은 ApiLimitExceeded(020)로 해석해야 한다."""
    body = (
        "<result><status>020</status><message>요청 제한을 초과하였습니다.</message></result>"
    ).encode()
    with pytest.raises(ApiLimitExceeded) as caught:
        _client(429, body).company("00000001")
    assert caught.value.code == "020"
    assert caught.value.status == 429
    assert caught.value.message == "요청 제한을 초과하였습니다."


@pytest.mark.parametrize("encoding", ["EUC-KR", "unknown-encoding"])
def test_unreadable_xml_encoding_preserves_http_status(encoding: str) -> None:
    body = (
        f'<?xml version="1.0" encoding="{encoding}"?><result><status>020</status></result>'
    ).encode()
    with pytest.raises(ApiError) as caught:
        _client(429, body).company("00000001")
    assert caught.value.status == 429
    assert caught.value.code == "429"
