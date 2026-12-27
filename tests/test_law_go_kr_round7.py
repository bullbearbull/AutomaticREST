"""국가법령정보 목록 검색의 오류 응답 회귀 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_go_kr import LawClient

OC = "round7-law-oc"


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> LawClient:
    return LawClient(OC, transport=transport, limiter=RateLimiter(0.0))


def test_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    """`Response` 아래에 겹쳐 온 인증 실패 JSON은 인증 거부로 읽는다."""
    body = json.dumps(
        {
            "Response": {
                "result": "가상 검증에 실패하였습니다.",
                "msg": "가상 서버 등록을 확인해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")
    client = _client(FakeTransport([(200, body)]))

    with pytest.raises(ApiError) as info:
        client.search("law")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "가상 검증에 실패하였습니다." in info.value.message
    assert "가상 서버 등록을 확인해 주세요." in info.value.message


@pytest.mark.parametrize(
    "body",
    [
        (
            "<!DOCTYPE html><html><head><title>가상 공동활용</title></head>"
            '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
        ).encode(),
        (
            "<html><head><title>가상 공동활용</title></head>"
            "<body><p>일시적인 오류입니다.</p></body></html>"
        ).encode(),
    ],
)
def test_html_error_page_on_http_200_is_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 브라우저용 오류 문서는 인증 거부로 읽는다."""
    client = _client(FakeTransport([(200, body)]))

    with pytest.raises(ApiError) as info:
        client.search("law")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message == "인증에 실패했습니다."
