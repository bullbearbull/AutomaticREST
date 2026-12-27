"""FRED 프리셋 7라운드 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import math
import urllib.parse
from collections.abc import Sequence
from pathlib import Path

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.fred import (
    COUNT_KEY,
    OBSERVATIONS_KEY,
    OFFSET_PARAM,
    SEARCH_LIMIT,
    SERIESS_KEY,
    FredClient,
    collect_fred,
    collect_fred_search,
)

#: 지어낸 키 — 영문 소문자·숫자 32자.
TEST_KEY = "q7w8e9r0t1y2u3i4o5p6a7s8d9f0g1h2"
SERIES = "QZTEST99"
SEARCH_WORDS = "invented series"
ENCODING = "utf-8-sig"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> FredClient:
    return FredClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _offsets(transport: FakeTransport) -> list[str]:
    offsets = []
    for url in transport.urls:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        offsets.append(query[OFFSET_PARAM][0])
    return offsets


def _csv_rows(path: Path) -> list[list[str]]:
    with path.open(encoding=ENCODING, newline="") as stream:
        return list(csv.reader(stream))


def test_a_full_search_page_without_a_count_reads_the_next_page() -> None:
    first_page = [{"id": f"QZ{number:04d}"} for number in range(SEARCH_LIMIT)]
    responses = [
        _json({SERIESS_KEY: first_page}),
        _json({SERIESS_KEY: [{"id": "QZLAST"}]}),
    ]
    transport = FakeTransport(responses)
    rows = _client(transport).search(SEARCH_WORDS)
    assert len(rows) == SEARCH_LIMIT + 1
    assert rows[-1] == {"id": "QZLAST"}
    assert _offsets(transport) == ["0", str(SEARCH_LIMIT)]


def test_collecting_no_observations_writes_a_header_only_csv(tmp_path: Path) -> None:
    transport = FakeTransport([_json({OBSERVATIONS_KEY: [], COUNT_KEY: 0})])
    path = collect_fred(
        tmp_path,
        SERIES,
        auth_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert _csv_rows(path) == [["series_id", "realtime_start", "realtime_end", "date", "value"]]


def test_collecting_no_search_results_writes_a_header_only_csv(tmp_path: Path) -> None:
    transport = FakeTransport([_json({SERIESS_KEY: [], COUNT_KEY: 0})])
    path = collect_fred_search(
        tmp_path,
        SEARCH_WORDS,
        auth_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    rows = _csv_rows(path)
    assert len(rows) == 1
    assert rows[0][:4] == ["id", "realtime_start", "realtime_end", "title"]
    assert "notes" in rows[0]


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf, "30", True, None])
def test_an_invalid_timeout_is_rejected_before_any_request(timeout: object) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        FredClient(
            TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
            timeout=timeout,  # type: ignore[arg-type]
        )
    assert transport.urls == []
