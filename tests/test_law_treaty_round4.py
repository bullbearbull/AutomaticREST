"""조약 응답의 목록 래퍼를 펼치는 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

from automaticrest.collect import client as collect
from automaticrest.collect.presets.law_treaty import TreatyClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def test_list_sections_are_flattened_like_single_objects() -> None:
    payload = {
        "BothTrtyService": {
            "조약내용": [{"조약내용": "제1조 전문"}],
            "조약기본정보": [{"조약일련번호": "1", "조약명_한글": "가상 조약"}],
            "추가정보": [{"체결대상국가한글": "가상국", "국가코드": "null"}],
        }
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = TreatyClient(
        "treaty-oc-1234567890",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )

    row = client.text(1)

    assert row["조약내용"] == "제1조 전문"
    assert row["조약일련번호"] == "1"
    assert row["조약명_한글"] == "가상 조약"
    assert row["체결대상국가한글"] == "가상국"
    assert row["국가코드"] == ""
    assert "조약기본정보" not in row
    assert "추가정보" not in row
