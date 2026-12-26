"""SEC 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.sec import SecClient

CONTACT = "someone.long+data@example.com"
CIK = "0000320193"
SUBMISSIONS = f"/submissions/CIK{CIK}.json"


class FakeTransport:
    """준비한 JSON 응답만 돌려주는 가짜 전송."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self._body = json.dumps(payload).encode()

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        del url, timeout, headers
        return 200, self._body


def test_company_pads_a_numeric_cik_like_the_other_rows() -> None:
    payload = {
        "cik": 320193,
        "name": "Example Inc.",
        "tickers": ["EXA", "EXB"],
        "filings": {"recent": {}, "files": []},
    }
    client = SecClient(CONTACT, transport=FakeTransport(payload), limiter=RateLimiter(0.0))

    row = client.company("320193")

    assert row["cik"] == CIK
    assert row["tickers"] == "EXA; EXB"
