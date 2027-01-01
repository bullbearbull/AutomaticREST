"""법령 전문 프리셋 비-200 오류 응답 문구 보존 회귀 테스트."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect.client import ApiError
from automaticrest.collect.presets import law_text

_NESTED_ERROR_JSON = json.dumps(
    {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
        }
    }
).encode("utf-8")

_ERROR_XML = (
    '<?xml version="1.0" encoding="utf-8"?><Response>'
    "<result>가상 검증 실패</result>"
    "<msg>가상 서버장비의 IP주소를 등록해 주세요.</msg>"
    "</Response>"
).encode()


@pytest.mark.parametrize("body", [_NESTED_ERROR_JSON, _ERROR_XML])
def test_non_200_response_envelope_keeps_message(body: bytes) -> None:
    with pytest.raises(ApiError) as exc_info:
        law_text._rows_from_body(body, 500, "001234")
    assert exc_info.value.code == "500"
    assert "IP주소" in str(exc_info.value)
