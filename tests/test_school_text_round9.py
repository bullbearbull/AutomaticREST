"""학교·공공기관 규정 본문 9차 점검 — HTTP 200으로 오는 오류 응답."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.school_text import SchoolRuleClient, collect_school_texts

KEY = "round9-school-oc-1234"
RULE_ID = "2200000088888"
NESTED_ERROR = json.dumps(
    {
        "Response": {
            "result": "가상 검증에 실패하였습니다.",
            "msg": "가상 서버 등록을 확인해 주세요.",
        }
    },
    ensure_ascii=False,
).encode("utf-8")
HTML_ERROR = (
    "<!DOCTYPE html><html><head><title>가상 공동활용</title></head>"
    '<body><div id="error500">페이지에 접속하지 못했습니다.</div></body></html>'
).encode()


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _client(transport: FakeTransport) -> SchoolRuleClient:
    return SchoolRuleClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def test_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    """`Response` 아래에 겹쳐 온 인증 실패 JSON은 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport((200, NESTED_ERROR))).text("school", rule_id=RULE_ID)

    assert caught.value.code == "access-denied"
    assert caught.value.status == 200
    assert "가상 검증에 실패하였습니다." in caught.value.message
    assert "가상 서버 등록을 확인해 주세요." in caught.value.message


def test_html_error_page_on_http_200_is_access_denied() -> None:
    """HTTP 200으로 온 브라우저용 오류 문서는 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport((200, HTML_ERROR))).text("school", rule_id=RULE_ID)

    assert caught.value.code == "access-denied"
    assert caught.value.status == 200


def test_plain_html_fragment_is_still_an_invalid_response() -> None:
    """오류 문서가 아닌 HTML 조각은 인증 거부가 아니라 해석하지 못한 응답이다."""
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport((200, b"<html></html>"))).text("school", rule_id=RULE_ID)

    assert caught.value.code == "invalid-response"
    assert caught.value.status == 200


@pytest.mark.parametrize("body", [NESTED_ERROR, HTML_ERROR])
def test_collect_does_not_hide_these_errors_as_missing(body: bytes, tmp_path: Path) -> None:
    with pytest.raises(ApiError) as caught:
        collect_school_texts(
            tmp_path,
            "school",
            [1, 2],
            oc=KEY,
            transport=FakeTransport((200, body), (200, body)),
            limiter=RateLimiter(0.0),
        )

    assert caught.value.code == "access-denied"
    assert not (tmp_path / "school_texts.csv").exists()
