"""국가법령정보 목록 검색의 빈 행·timeout·전체 건수 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_go_kr import LawClient

OC = "round9-law-oc"


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _client(body: dict[str, Any]) -> LawClient:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    return LawClient(OC, transport=FakeTransport([(200, payload)]), limiter=RateLimiter(0.0))


@pytest.mark.parametrize("rows", [{}, "", [{}]])
def test_empty_row_value_with_zero_total_gives_no_rows(rows: object) -> None:
    """전체 0건인데 행 자리가 빈 객체·빈 글자면 빈 행을 만들지 않는다."""
    client = _client({"LawSearch": {"totalCnt": "0", "page": "1", "law": rows}})

    assert client.search("law") == []


@pytest.mark.parametrize("timeout", [0, -1.0, float("nan"), float("inf"), True, "30"])
def test_invalid_timeout_is_rejected_at_construction(timeout: object) -> None:
    """0 이하·무한·참·글자 timeout은 전송까지 보내지 않고 거절한다."""
    with pytest.raises(ValueError, match="timeout"):
        LawClient(OC, timeout=timeout)  # type: ignore[arg-type]


def test_negative_integer_total_count_is_invalid_response() -> None:
    """음수 전체 건수는 글자로 올 때와 같이 잘못된 응답으로 본다."""
    client = _client(
        {
            "LawSearch": {
                "totalCnt": -5,
                "page": 1,
                "law": [{"법령명한글": "가상법"}],
            }
        }
    )

    with pytest.raises(ApiError) as info:
        client.search("law")

    assert info.value.code == "invalid-response"
