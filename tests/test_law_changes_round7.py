"""법령 변경·삭제 오류 응답 회귀 테스트 — HTTP 200으로 온 겹친 JSON·HTML 오류 문서."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_changes_daily import LawChangeClient

OC = "round7-changes-oc"


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _client(body: bytes) -> LawChangeClient:
    return LawChangeClient(OC, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0))


def test_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    body = json.dumps(
        {
            "Response": {
                "result": "사용자 정보 검증에 실패하였습니다.",
                "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")

    with pytest.raises(ApiError) as info:
        _client(body).changed("20230101", "20230101")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


@pytest.mark.parametrize(
    "body",
    [
        (
            '\r\n\r\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
            '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\r\n'
            '<html xmlns="http://www.w3.org/1999/xhtml">\r\n<head>\r\n'
            "<title>국가법령정보센터 | 오류페이지</title>\r\n</head>\r\n<body>\r\n"
            '<div class="errorpage"><h2>:: 페이지를 찾을수 없습니다.</h2></div>\r\n'
            "</body>\r\n</html>"
        ).encode(),
        (
            "<html><head><title>국가법령정보센터</title></head><body>"
            '<div id="error500">미신청된 목록/본문에 대한 접근입니다.</div></body></html>'
        ).encode(),
        (
            "<html><head><title>국가법령정보센터</title></head><body>"
            "<p>일시적인 오류입니다.</p></body></html>"
        ).encode(),
        (
            "<!DOCTYPE html><html><head><title>오류</title></head><body>"
            '<div id="error500">일시적인 오류가 발생하였습니다.</div></body></html>'
        ).encode(),
    ],
)
def test_html_error_page_on_http_200_is_access_denied(body: bytes) -> None:
    with pytest.raises(ApiError) as info:
        _client(body).changed("20230101", "20230101")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message == "인증에 실패했습니다."


def test_nested_json_error_envelope_while_listing_deleted_is_access_denied() -> None:
    body = json.dumps(
        {
            "Response": {
                "result": "사용자 정보 검증에 실패하였습니다.",
                "msg": "IP주소를 등록해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")

    with pytest.raises(ApiError) as info:
        _client(body).deleted("20231013", "20231016", "법령")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
