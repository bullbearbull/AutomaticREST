"""위임 대상의 제목과 조문 정보가 섞이는 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

from automaticrest.collect import client as collect
from automaticrest.collect.presets.law_delegated import LawDelegatedClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def test_a_rule_part_does_not_inherit_a_law_title() -> None:
    payload = {
        "lsDelegated": {
            "법령": {
                "법령정보": {"법령ID": "001234", "법령명": "가나다법"},
                "위임조문정보": {
                    "조정보": {"조문번호": "1"},
                    "위임정보": {
                        "위임법령제목": "가나다령",
                        "위임행정규칙조문정보": {
                            "위임행정규칙제목": "가나다규칙",
                            "위임행정규칙조문번호": "5",
                        },
                    },
                },
            }
        }
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = LawDelegatedClient(
        "fake-delegated-oc",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )

    rows = client.links("001234")

    assert len(rows) == 1
    assert rows[0]["위임법령제목"] == ""
    assert rows[0]["위임행정규칙제목"] == "가나다규칙"
    assert rows[0]["위임행정규칙조문번호"] == "5"
