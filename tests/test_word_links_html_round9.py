"""용어 연계 프리셋의 중첩 Response 오류 응답 처리를 검증한다."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_go_kr as law
from automaticrest.collect.presets.law_word_links import WordLinkClient

TEST_OC = "word-links-round9-oc"
NESTED_ERROR = {
    "Response": {
        "result": "사용자 정보 검증에 실패하였습니다.",
        "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
    }
}


def _client(status: int, payload: object) -> WordLinkClient:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return WordLinkClient(
        TEST_OC,
        transport=lambda _u, _t: (status, body),
        limiter=c.RateLimiter(0.0),
    )


def test_http_200_nested_response_error_raises_access_denied() -> None:
    """HTTP 200의 중첩 Response 오류 응답도 access-denied와 실제 문구로 올려야 한다."""
    with pytest.raises(c.ApiError) as exc_info:
        _client(200, NESTED_ERROR).legal_terms_for("가상어")
    assert exc_info.value.code == law.ACCESS_DENIED
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)


def test_non_200_nested_response_error_keeps_message() -> None:
    """비-200 응답의 중첩 Response 오류 문구도 잃지 않아야 한다."""
    with pytest.raises(c.ApiError) as exc_info:
        _client(500, NESTED_ERROR).legal_terms_for("가상어")
    assert exc_info.value.code == "500"
    assert "사용자 정보 검증에 실패하였습니다." in str(exc_info.value)
