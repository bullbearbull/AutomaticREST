"""대만 거래소 프리셋 회귀 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import json
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.twse import TwseClient


def _rows(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    body = json.dumps(data, ensure_ascii=False).encode()
    client = TwseClient(
        transport=lambda _url, _timeout: (200, body),
        limiter=RateLimiter(0.0),
    )
    return client.announcements()


def test_fullwidth_speaker_time_becomes_six_ascii_digits() -> None:
    assert _rows(
        [{"發言時間": "\uff17\uff10\uff10\uff10\uff13", "主旨": "\uff17\uff10\uff10\uff10\uff13"}]
    ) == [{"發言時間": "070003", "主旨": "\uff17\uff10\uff10\uff10\uff13"}]


def test_surrogate_pair_reference_becomes_one_character() -> None:
    assert _rows([{"公司名稱": "&#xD840;&#xDC00;明", "主旨": "&#xD840;字"}]) == [
        {"公司名稱": "\U00020000明", "主旨": "&#xD840;字"}
    ]


def test_numeric_references_in_column_names_are_decoded() -> None:
    assert _rows([{"&#32;公司&#21517;稱 ": "甲公司"}]) == [{"公司名稱": "甲公司"}]


def test_a_pair_after_an_unmatched_high_reference_is_still_joined() -> None:
    rows = _rows([{"公司名稱": "&#xD840;&#xD840;&#xDC00;"}])
    assert rows[0]["公司名稱"] == "&#xD840;\U00020000"


def test_colliding_column_names_keep_both_values() -> None:
    rows = _rows([{"公司名稱": "甲", "&#20844;司名稱": "乙"}])
    assert rows == [{"公司名稱": "甲", "&#20844;司名稱": "乙"}]
