"""법령 별표·서식 수집의 오류 응답과 종류 검사를 확인한다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_tables import LawTableClient

KEY = "round4-oc-test-123"


class FakeTransport:
    """준비한 응답만 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self._responses.pop(0)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _page(rows: object, total: int = 0, page: int = 1) -> tuple[int, bytes]:
    return 200, _json({"x": {"target": "licbyl", "totalCnt": total, "page": page, "rows": rows}})


def _client(transport: FakeTransport) -> LawTableClient:
    return LawTableClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def test_xml_access_denied_envelope_on_http_200_is_access_denied() -> None:
    """HTTP 200 XML 오류 응답은 접근 거부 오류로 알려야 한다."""
    body = (
        "<Response>"
        "<result>가상 인증에 실패하였습니다.</result>"
        "<msg>가상 서버 주소를 등록해 주세요.</msg>"
        "</Response>"
    ).encode()
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport([(200, body)])).search("가상 별표")

    assert caught.value.code == "access-denied"
    assert "가상 인증에 실패하였습니다." in caught.value.message
    assert "가상 서버 주소를 등록해 주세요." in caught.value.message


def test_float_kind_is_rejected_before_request() -> None:
    """정수가 아닌 종류는 요청을 보내기 전에 거부해야 한다."""
    kind: Any = 1.0
    transport = FakeTransport([_page([], total=0)])
    with pytest.raises(ValueError):
        _client(transport).search("가상 별표", kind=kind)

    assert transport.urls == []
