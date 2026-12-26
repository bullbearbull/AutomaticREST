"""5차 결정례 수집 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_detc import DetcClient
from automaticrest.collect.presets.law_ftc import FtcClient
from automaticrest.collect.presets.law_opinions import LawOpinionClient

KEY = "test-oc"


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 요청 주소를 모은다."""

    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


def _list_payload() -> dict[str, Any]:
    row = {"헌재결정례일련번호": "1", "사건명": "가상 사건"}
    return {"x": {"section": {"target": "detc", "totalCnt": 1, "page": 1, "rows": [row]}}}


def test_detc_search_trims_query_and_omits_blank_query() -> None:
    transport = FakeTransport(_json(_list_payload()), _json(_list_payload()))
    client = DetcClient(KEY, transport=transport, limiter=RateLimiter(0.0))
    client.search(" 가상 ")
    client.search("   ")

    assert _query(transport.urls[0])["query"] == ["가상"]
    assert "query" not in _query(transport.urls[1])
    with pytest.raises(ValueError):
        client.search("   ", search_scope=1)


def test_detc_text_rejects_another_decision_number() -> None:
    payload = {"decision": {"헌재결정례일련번호": "2", "전문": "다른 결정"}}
    with pytest.raises(ApiError) as caught:
        DetcClient(KEY, transport=FakeTransport(_json(payload)), limiter=RateLimiter(0.0)).text(1)
    assert caught.value.code == "invalid-response"

    same = {"decision": {"헌재결정례일련번호": "01", "전문": "본문"}}
    row = DetcClient(KEY, transport=FakeTransport(_json(same)), limiter=RateLimiter(0.0)).text(1)
    assert row["본문상태"] == "있음"


def test_detc_text_cleans_known_html_only() -> None:
    decision = {
        "헌재결정례일련번호": "1",
        "전문": "첫 줄<br/>둘째 줄&nbsp;끝",
        "판시사항": "<table><tr><td>100</td><td>200</td></tr></table>",
        "결정요지": "근거 <개정 2020.1.1.> 보존",
    }
    row = DetcClient(
        KEY, transport=FakeTransport(_json({"x": decision})), limiter=RateLimiter(0.0)
    ).text(1)
    assert row["전문"] == "첫 줄\n둘째 줄 끝"
    assert row["판시사항"] == "100 200"
    assert row["결정요지"] == "근거 <개정 2020.1.1.> 보존"


def test_ftc_cleans_decision_and_details_html() -> None:
    decision = {
        "결정문일련번호": "00123",
        "이유": '<b>답변</b> <img id="1"></img>본문',
        "피심정보명": "<b>가</b>",
        "피심정보내용": "내용&nbsp;가",
        "각주번호": "1",
        "각주내용": "<p>첫 줄</p><p>둘째 줄</p>",
    }
    client = FtcClient(
        KEY, transport=FakeTransport(_json({"x": decision})), limiter=RateLimiter(0.0)
    )
    assert client.decision(123)["이유"] == '답변 <img id="1"></img>본문'
    rows = client.details(123)
    assert [(row["이름"], row["내용"]) for row in rows] == [
        ("가", "내용 가"),
        ("1", "첫 줄\n\n둘째 줄"),
    ]


def test_opinion_cleans_html_and_checks_body_status_after_cleaning() -> None:
    expc = {"법령해석례일련번호": "000123", "회답": "<p>회답</p><p>본문</p>"}
    row = LawOpinionClient(
        KEY, transport=FakeTransport(_json({"x": expc})), limiter=RateLimiter(0.0)
    ).text("expc", 123)
    assert row["회답"] == "회답\n\n본문"
    assert row["본문상태"] == "있음"

    decc = {"행정심판례일련번호": "000123", "주문": "<br/>", "이유": "&nbsp;"}
    empty = LawOpinionClient(
        KEY, transport=FakeTransport(_json({"x": decc})), limiter=RateLimiter(0.0)
    ).text("decc", 123)
    assert empty["주문"] == ""
    assert empty["본문상태"] == "없음"
