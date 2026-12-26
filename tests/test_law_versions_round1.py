"""법령 판 목록·전문 수집의 오류 응답 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_versions import LawVersionClient

OC = "versions-round1-oc"
LAW_ID = "010513"
MST = "166520"
EF_YD = "20151007"


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> LawVersionClient:
    return LawVersionClient(OC, transport=transport, limiter=RateLimiter(0.0))


def _xml_error() -> tuple[int, bytes]:
    body = (
        "<Response>"
        "<result>사용자 정보 검증에 실패하였습니다.</result>"
        "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
        "</Response>"
    ).encode()
    return 200, body


def _json_error() -> tuple[int, bytes]:
    body = {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
        }
    }
    return 200, json.dumps(body, ensure_ascii=False).encode("utf-8")


def _html_error_page() -> tuple[int, bytes]:
    body = (
        "<!DOCTYPE html><html><head><title>국가법령정보 공동활용</title></head>"
        '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
    ).encode()
    return 200, body


def test_versions_reports_an_xml_access_error_on_http_200() -> None:
    transport = FakeTransport([_xml_error()])
    with pytest.raises(ApiError) as info:
        _client(transport).versions(LAW_ID)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


def test_text_reports_an_xml_access_error_on_http_200() -> None:
    transport = FakeTransport([_xml_error()])
    with pytest.raises(ApiError) as info:
        _client(transport).text(MST, EF_YD)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


def test_versions_reports_a_nested_json_access_error_on_http_200() -> None:
    transport = FakeTransport([_json_error()])
    with pytest.raises(ApiError) as info:
        _client(transport).versions(LAW_ID)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


def test_text_reports_a_nested_json_access_error_on_http_200() -> None:
    transport = FakeTransport([_json_error()])
    with pytest.raises(ApiError) as info:
        _client(transport).text(MST, EF_YD)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


def test_versions_reports_an_html_error_page_as_access_denied_on_http_200() -> None:
    transport = FakeTransport([_html_error_page()])
    with pytest.raises(ApiError) as info:
        _client(transport).versions(LAW_ID)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message


def test_text_reports_an_html_error_page_as_access_denied_on_http_200() -> None:
    transport = FakeTransport([_html_error_page()])
    with pytest.raises(ApiError) as info:
        _client(transport).text(MST, EF_YD)
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message
