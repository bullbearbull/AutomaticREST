"""법령 검색·법령용어의 겹친 쪽·빈 결과·오류 문서 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_terms as lt
from automaticrest.collect.presets.law_go_kr import LawClient

OC = "round10-law-oc"


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = timeout
        self.urls.append(url)
        return self._responses.pop(0)


def _json(payload: dict[str, Any]) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _law_page(numbers: Sequence[int], page: int, total: int = 4) -> tuple[int, bytes]:
    rows = [{"법령일련번호": number, "법령명한글": f"가상{number}법"} for number in numbers]
    return _json({"LawSearch": {"totalCnt": str(total), "page": str(page), "law": rows}})


def _law_client(transport: FakeTransport) -> LawClient:
    return LawClient(OC, transport=transport, limiter=c.RateLimiter(0.0))


def _meaning(number: int) -> dict[str, Any]:
    return {
        "법령용어일련번호": number,
        "법령용어명_한글": "가상의말",
        "법령용어정의": f"뜻 {number}",
    }


def test_law_search_overlap_between_pages_is_not_duplicated() -> None:
    """쪽 경계에서 같은 행이 다시 오면 한 번만 담고 모자란 행까지 받는다."""
    transport = FakeTransport([_law_page([1, 2], 1), _law_page([2, 3], 2), _law_page([3, 4], 3)])

    rows = _law_client(transport).search("law", display=2)

    assert [row["법령일련번호"] for row in rows] == [1, 2, 3, 4]
    assert len(transport.urls) == 3


def test_law_search_fully_repeated_page_is_an_error() -> None:
    """다음 쪽이 앞쪽 행만 다시 담으면 중복 결과를 돌려주지 않는다."""
    transport = FakeTransport([_law_page([1, 2], 1), _law_page([1, 2], 2)])

    with pytest.raises(c.ApiError) as info:
        _law_client(transport).search("law", display=2)

    assert info.value.code == "invalid-response"


def test_term_overlap_between_pages_is_not_duplicated() -> None:
    """법령용어 쪽 경계에서 같은 뜻이 다시 와도 한 번만 담는다."""
    first = _json({"totalCnt": "3", "목록": [_meaning(1), _meaning(2)]})
    second = _json({"totalCnt": "3", "목록": [_meaning(2), _meaning(3)]})
    client = lt.TermClient(OC, transport=FakeTransport([first, second]), limiter=c.RateLimiter(0.0))

    rows = client.term("가상의말")

    assert [row["법령용어일련번호"] for row in rows] == [1, 2, 3]


def test_law_search_no_result_nested_under_response_is_empty() -> None:
    """`Response` 아래에 겹친 검색 결과의 0건은 빈 목록이다."""
    body = _json({"Response": {"LawSearch": {"totalCnt": "0", "page": "1"}}})

    assert _law_client(FakeTransport([body])).search("law") == []


def test_term_html_error_page_on_http_200_is_access_denied() -> None:
    """HTTP 200으로 온 브라우저용 오류 문서는 인증 거부로 읽는다."""
    body = (
        "<!DOCTYPE html><html><head><title>가상 공동활용</title></head>"
        '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
    ).encode()
    client = lt.TermClient(OC, transport=FakeTransport([(200, body)]), limiter=c.RateLimiter(0.0))

    with pytest.raises(c.ApiError) as info:
        client.term("가상의말")

    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message == "인증에 실패했습니다."
