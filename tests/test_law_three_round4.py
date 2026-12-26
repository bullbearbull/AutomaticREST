"""하위 법령 이름의 빈 값 대체를 확인하는 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from automaticrest.collect import client as collect
from automaticrest.collect.presets.law_three import LawThreeClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _article(number: str, **changes: Any) -> dict[str, Any]:
    return {"조번호": number, "조가지번호": "00", "조제목": "", "조내용": "", **changes}


def test_empty_lower_law_name_falls_back_to_law_name() -> None:
    payload = {
        "기본정보": {
            "법령ID": "001234",
            "법령일련번호": "0001",
            "법령명": "가나다법",
            "시행일자": "20260101",
            "삼단비교존재여부": "Y",
        },
        "위임조문삼단비교": {
            "법률조문": {
                "조번호": "1",
                "시행령조문": _article("2", 하위법령명="", 법령명="가나다법 시행령"),
            }
        },
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = LawThreeClient(
        "fake-three-oc",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )

    rows = client.links("001234")

    assert len(rows) == 1
    assert rows[0]["하위법령명"] == "가나다법 시행령"
