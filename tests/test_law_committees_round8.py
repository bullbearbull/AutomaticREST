"""위원회 결정문 중첩 오류 응답 처리를 검증한다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_committees import CommitteeClient

KEY = "committee-oc-test-123"


class FakeTransport:
    """준비한 응답만 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = iter(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        return next(self._responses)


def test_http_200_nested_response_error_raises_access_denied() -> None:
    """HTTP 200 본문의 Response 안에 인증 실패 글이 있어도 access-denied로 올려야 한다."""
    payload = {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
        }
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = CommitteeClient(KEY, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0))

    with pytest.raises(ApiError) as exc_info:
        client.decision("ppc", 101)

    assert exc_info.value.code == "access-denied"
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)


def test_non_200_nested_response_error_keeps_message() -> None:
    """비-200 응답의 Response 안에 오류 글이 있으면 그 문구를 유지해야 한다."""
    payload = {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
        }
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = CommitteeClient(KEY, transport=FakeTransport([(500, body)]), limiter=RateLimiter(0.0))

    with pytest.raises(ApiError) as exc_info:
        client.decision("ppc", 101)

    assert exc_info.value.code == "500"
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)
