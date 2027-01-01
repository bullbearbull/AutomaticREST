"""별표·서식 조회의 중첩 JSON·XML 오류 응답 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_tables import LawTableClient

KEY = "round10-law-tables-oc"


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _nested_json_error() -> bytes:
    return json.dumps(
        {
            "Response": {
                "result": "사용자 인증에 실패하였습니다.",
                "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode()


def _xml_error() -> bytes:
    return (
        "<Response>"
        "<result>사용자 인증에 실패하였습니다.</result>"
        "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
        "</Response>"
    ).encode()


def test_law_tables_nested_json_error_on_http_200_is_access_denied() -> None:
    client = LawTableClient(
        KEY, transport=FakeTransport([(200, _nested_json_error())]), limiter=RateLimiter(0.0)
    )

    with pytest.raises(ApiError) as info:
        client.search("가상 별표")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 인증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


@pytest.mark.parametrize("body", [_nested_json_error(), _xml_error()])
def test_law_tables_non_200_nested_json_and_xml_keep_error_message(body: bytes) -> None:
    client = LawTableClient(KEY, transport=FakeTransport([(403, body)]), limiter=RateLimiter(0.0))

    with pytest.raises(ApiError) as info:
        client.search("가상 별표")

    assert info.value.code == "403"
    assert info.value.status == 403
    assert "사용자 인증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message
