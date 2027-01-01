"""FRED 프리셋 9라운드 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets.fred import FredClient

#: 지어낸 키 — 영문 소문자·숫자 32자.
TEST_KEY = "q7w8e9r0t1y2u3i4o5p6a7s8d9f0g1h2"
SERIES = "QZTEST99"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 순서대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(responses: Sequence[tuple[int, bytes]]) -> FredClient:
    return FredClient(TEST_KEY, transport=FakeTransport(responses), limiter=RateLimiter(0.0))


def test_error_messages_do_not_repeat_caller_values() -> None:
    client = _client([])
    with pytest.raises(ValueError) as series_error:
        client.observations(987654)  # type: ignore[arg-type]
    assert "987654" not in str(series_error.value)
    with pytest.raises(ValueError) as date_error:
        client.observations(SERIES, start="2099-13-45")
    assert "2099-13-45" not in str(date_error.value)
    with pytest.raises(ValueError) as units_error:
        client.observations(SERIES, units="inventedunits")
    assert "inventedunits" not in str(units_error.value)


def test_an_error_code_written_as_text_is_an_error() -> None:
    client = _client([_json({"error_code": " 429 ", "error_message": "invented limit"})])
    with pytest.raises(ApiLimitExceeded) as error:
        client.observations(SERIES)
    assert error.value.code == "429"


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_a_non_finite_json_constant_is_invalid_response(constant: bytes) -> None:
    body = b'{"observations": [{"date": "2026-01-01", "value": ' + constant + b'}], "count": 1}'
    client = _client([(200, body)])
    with pytest.raises(ApiError) as error:
        client.observations(SERIES)
    assert error.value.code == "invalid-response"


def test_deeply_nested_observation_preserves_finite_value() -> None:
    depth = 600
    nested = b"[" * depth + b"1" + b"]" * depth
    body = b'{"observations":[{"value":' + nested + b'}],"count":1}'
    rows = _client([(200, body)]).observations(SERIES)
    value = rows[0]["value"]
    for _ in range(depth):
        assert isinstance(value, list) and len(value) == 1
        value = value[0]
    assert value == 1
