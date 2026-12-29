"""법령 체계도 프리셋의 중첩 Response 오류 응답 처리를 검증한다."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_go_kr import ACCESS_DENIED
from automaticrest.collect.presets.law_tree import TreeClient

TEST_OC = "tree-oc-round8-1234"
NESTED_ERROR = {
    "Response": {
        "result": "사용자 정보 검증에 실패하였습니다.",
        "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
    }
}


def _client(status: int, payload: object) -> TreeClient:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return TreeClient(TEST_OC, transport=lambda _u, _t: (status, body), limiter=RateLimiter(0.0))


def test_http_200_nested_response_error_raises_access_denied() -> None:
    """HTTP 200의 중첩 Response 오류 응답도 access-denied와 실제 문구로 올려야 한다."""
    with pytest.raises(ApiError) as exc_info:
        _client(200, NESTED_ERROR).tree(100)
    assert exc_info.value.code == ACCESS_DENIED
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)


def test_non_200_nested_response_error_keeps_message() -> None:
    """비-200 응답의 중첩 Response 오류 문구도 잃지 않아야 한다."""
    with pytest.raises(ApiError) as exc_info:
        _client(500, NESTED_ERROR).tree(100)
    assert exc_info.value.code == "500"
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)
