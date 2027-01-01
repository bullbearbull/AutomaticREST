"""중첩 Response 오류 응답 처리 회귀 테스트."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect.client import ApiError
from automaticrest.collect.presets import law_detc, law_ftc, law_opinions
from automaticrest.collect.presets.law_go_kr import ACCESS_DENIED

_NESTED_ERROR_BODY = json.dumps(
    {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
        }
    }
).encode("utf-8")


@pytest.mark.parametrize("module", [law_detc, law_opinions, law_ftc])
def test_http_200_nested_response_error_raises_access_denied(module: object) -> None:
    payload_fn = module._payload  # type: ignore[attr-defined]
    with pytest.raises(ApiError) as exc_info:
        payload_fn(_NESTED_ERROR_BODY, 200)
    assert exc_info.value.code == ACCESS_DENIED
    assert "IP주소" in str(exc_info.value)


@pytest.mark.parametrize("module", [law_detc, law_opinions, law_ftc])
def test_non_200_nested_response_error_keeps_message(module: object) -> None:
    payload_fn = module._payload  # type: ignore[attr-defined]
    with pytest.raises(ApiError) as exc_info:
        payload_fn(_NESTED_ERROR_BODY, 500)
    assert exc_info.value.code == "500"
    assert "IP주소" in str(exc_info.value)
