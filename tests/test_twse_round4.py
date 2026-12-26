"""대만 거래소 프리셋 회귀 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import json

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.twse import TwseClient


def test_encoded_edge_whitespace_is_removed_before_time_normalization() -> None:
    body = json.dumps(
        [{"發言時間": "&#32;70003&#32;", "主旨": "&#10;公告&#9;"}],
        ensure_ascii=False,
    ).encode()
    client = TwseClient(
        transport=lambda _url, _timeout: (200, body),
        limiter=RateLimiter(0.0),
    )

    assert client.announcements() == [{"發言時間": "070003", "主旨": "公告"}]
