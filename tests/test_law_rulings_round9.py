"""국가법령정보 법령해석·재결례 후속 버그 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_rulings import RulingClient

TEST_OC = "fake-ruling-oc-1234567890"


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        self.calls += 1
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> RulingClient:
    return RulingClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def _record() -> dict[str, Any]:
    return {"법령해석일련번호": 5, "안건명": "가상 안건", "회답": "가상 회답"}


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "30"])
def test_wrong_timeout_stops_before_sending(timeout: object) -> None:
    """잘못된 timeout은 전송까지 가지 않고 만들 때 거절한다."""
    transport = FakeTransport([_json({"x": _record()})])
    with pytest.raises(ValueError):
        RulingClient(
            TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
            timeout=timeout,  # type: ignore[arg-type]
        )
    assert transport.calls == 0


@pytest.mark.parametrize("empty", [[], None, "", {}])
def test_empty_target_beside_a_record_does_not_drop_the_row(empty: object) -> None:
    """빈 target 칸 옆에 실제 항목이 있으면 행을 버리지 않는다."""
    payload = {"moelCgmExpc": empty, "CgmExpcService": _record()}
    row = _client(FakeTransport([_json(payload)])).ruling("moelCgmExpc", 5)
    assert row is not None
    assert row["안건명"] == "가상 안건"
    assert row["회답"] == "가상 회답"


@pytest.mark.parametrize(
    "body",
    [
        b'<html\nlang="ko"><head><title>error</title></head><body>bad</body></html>',
        b'<html\tlang="ko"><body>error</body></html>',
    ],
)
def test_html_error_page_with_whitespace_after_html_is_access_denied(body: bytes) -> None:
    """html 태그 뒤에 줄바꿈·탭이 온 오류 문서도 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([(200, body)])).ruling("moelCgmExpc", 5)
    assert info.value.code == "access-denied"
