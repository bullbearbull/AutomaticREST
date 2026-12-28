"""위원회 결정문 목록 오류 응답 회귀 테스트 — HTTP 200으로 온 겹친 JSON·HTML 오류 문서."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_committee_lists import CommitteeListClient

OC = "round7-committee-oc"


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _client(body: bytes) -> CommitteeListClient:
    return CommitteeListClient(OC, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0))


def test_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    body = json.dumps(
        {
            "Response": {
                "result": "가상 검증 실패 안내",
                "msg": f"가상 등록 안내 {OC}",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")

    with pytest.raises(ApiError) as info:
        _client(body).search("ppc")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "가상 검증 실패 안내" in info.value.message
    assert "가상 등록 안내" in info.value.message
    assert OC not in str(info.value)


@pytest.mark.parametrize(
    "body",
    [
        (
            '\r\n\r\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
            '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\r\n'
            '<html xmlns="http://www.w3.org/1999/xhtml">\r\n<head>\r\n'
            "<title>가상 공동활용 | 오류페이지</title>\r\n</head>\r\n<body>\r\n"
            '<div class="errorpage"><h2>가상 페이지 안내</h2></div>\r\n'
            "</body>\r\n</html>"
        ).encode(),
        (
            "<html><head><title>가상 공동활용</title></head><body>"
            '<div id="error500">가상 미신청 안내</div></body></html>'
        ).encode(),
        (
            "<!DOCTYPE html><html><head><title>가상 오류</title></head><body>"
            '<div id="error500">가상 일시 오류 안내</div></body></html>'
        ).encode(),
    ],
)
def test_html_error_page_on_http_200_is_access_denied(body: bytes) -> None:
    with pytest.raises(ApiError) as info:
        _client(body).search("ppc")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message == "인증에 실패했습니다."


def test_html_without_error_markings_is_still_invalid_response() -> None:
    with pytest.raises(ApiError) as info:
        _client(b"<html></html>").search("ppc")

    assert info.value.code == "invalid-response"
