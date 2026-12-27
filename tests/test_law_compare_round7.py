"""신구법 비교의 오류 응답과 빈 조문 목록 회귀 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_compare import CompareClient

OC = "round7-compare-oc"


class FakeTransport:
    """준비한 응답 하나만 돌려준다."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self._status = status

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._status, self._body


def _client(transport: FakeTransport) -> CompareClient:
    return CompareClient(OC, transport=transport, limiter=RateLimiter(0.0))


def _json(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    """`Response` 아래에 겹쳐 온 인증 실패 JSON도 인증 거부로 읽는다."""
    body = _json(
        {
            "Response": {
                "result": "가상 검증에 실패하였습니다.",
                "msg": "가상 서버 등록을 확인해 주세요.",
            }
        }
    )

    with pytest.raises(ApiError) as info:
        _client(FakeTransport(body)).changes(1)

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "가상 검증에 실패하였습니다." in info.value.message
    assert "가상 서버 등록을 확인해 주세요." in info.value.message


@pytest.mark.parametrize(
    "body",
    [
        (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN">\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>가상 공동활용</title></head>'
            '<body><div id="error500">미신청된 목록/본문에 대한 접근입니다.</div></body></html>'
        ).encode(),
        (
            "<html><head><title>가상 공동활용</title></head>"
            "<body><p>일시적인 오류입니다.</p></body></html>"
        ).encode(),
    ],
)
def test_html_error_page_on_http_200_is_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 브라우저용 오류 문서는 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as info:
        _client(FakeTransport(body)).changes(1)

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message == "인증에 실패했습니다."


@pytest.mark.parametrize(
    "old, new",
    [("", {"조문": ""}), ("", ""), ({"조문": ""}, {"조문": {}})],
)
def test_empty_article_lists_give_no_row(old: object, new: object) -> None:
    """빈 글자·빈 객체로 온 빈 조문 목록은 조문이 아니라 빈 자리다."""
    payload = {
        "OldAndNewService": {
            "구조문_기본정보": {"법령명": "가나다법", "법령ID": "001234"},
            "신조문_기본정보": {"법령명": "가나다법", "법령ID": "001234"},
            "구조문목록": old,
            "신조문목록": new,
        }
    }

    assert _client(FakeTransport(_json(payload))).changes(1) == []
