"""FRED 프리셋 4차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.fred import (
    SEARCH_LIMIT,
    FredClient,
    collect_fred_search,
)

#: 지어낸 키 — 영문 소문자·숫자 32자.
TEST_KEY = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
SEARCH_TEXT = "made up words"
ROW_ID = "id"
#: 서비스가 검색 결과로 열어 주는 최대 행 수와 그 안의 마지막 offset.
WINDOW_ROWS = 5000
LAST_OFFSET = WINDOW_ROWS - SEARCH_LIMIT
#: 창을 넘는 지어낸 전체 건수.
TOTAL = 6000
#: 창 밖 요청에 서비스가 돌려주는 오류 본문.
WINDOW_ERROR = json.dumps(
    {"error_message": "made up search window error"}, ensure_ascii=False
).encode("utf-8")


class FakeSearchTransport:
    """검색 결과를 쪽마다 만들어 주고, 창 밖의 offset은 서비스처럼 거절한다."""

    def __init__(self, total: int) -> None:
        self._total = total
        self.offsets: list[int] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        offset = int(query["offset"][0])
        limit = int(query["limit"][0])
        self.offsets.append(offset)
        if offset > LAST_OFFSET:
            return 400, WINDOW_ERROR
        end = min(offset + limit, self._total, WINDOW_ROWS)
        rows: list[dict[str, Any]] = [{ROW_ID: f"S{index}"} for index in range(offset, end)]
        payload = {"count": self._total, "offset": offset, "seriess": rows}
        return 200, json.dumps(payload).encode("utf-8")


def test_search_stops_at_the_service_window() -> None:
    """검색 결과가 창을 넘으면 받을 수 있는 5000행까지만 받고 더 요청하지 않는다."""
    transport = FakeSearchTransport(TOTAL)
    client = FredClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))
    rows = client.search(SEARCH_TEXT)
    assert [row[ROW_ID] for row in rows] == [f"S{index}" for index in range(WINDOW_ROWS)]
    assert transport.offsets == [0, SEARCH_LIMIT, SEARCH_LIMIT * 2, SEARCH_LIMIT * 3, LAST_OFFSET]


def test_search_max_rows_above_the_window_writes_window_rows(tmp_path: Path) -> None:
    """max_rows가 창보다 커도 받을 수 있는 만큼만 CSV에 저장한다."""
    transport = FakeSearchTransport(TOTAL)
    path = collect_fred_search(
        tmp_path,
        SEARCH_TEXT,
        max_rows=TOTAL,
        auth_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert transport.offsets[-1] == LAST_OFFSET
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == WINDOW_ROWS


def test_search_says_when_the_window_cuts_the_results(capsys: pytest.CaptureFixture[str]) -> None:
    """창에 막혀 다 받지 못하면 오류 출력에 알린다."""
    client = FredClient(TEST_KEY, transport=FakeSearchTransport(TOTAL), limiter=RateLimiter(0.0))
    client.search(SEARCH_TEXT)
    message = capsys.readouterr().err
    assert str(TOTAL) in message
    assert str(WINDOW_ROWS) in message
