"""위원회 결정문의 선택 필드 보존을 검증한다."""

from __future__ import annotations

import json
from collections.abc import Sequence

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_committees import CommitteeClient

KEY = "committee-oc-test-123"


class FakeTransport:
    """준비한 응답만 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = iter(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        return next(self._responses)


def test_footnotes_from_a_committee_without_declared_footnote_fields_are_kept() -> None:
    """선택 필드로 온 각주도 다른 위원회처럼 한 칸으로 남겨야 한다."""
    payload = {
        "wrapper": {
            "결정문일련번호": 77,
            "기관명": "가상 위원회",
            "안건명": "가상 안건",
            "각주번호": ["1", 2],
            "각주내용": ["첫 각주", "둘째 각주"],
        }
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    client = CommitteeClient(KEY, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0))

    row = client.decision("ppc", 77)

    assert row["각주"] == "1 첫 각주\n2 둘째 각주"
    assert "각주번호" not in row
    assert "각주내용" not in row
