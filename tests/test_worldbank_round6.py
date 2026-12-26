"""세계은행 프리셋의 여섯 번째 버그 수정 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.worldbank import WorldBankClient, collect_worldbank

OK = 200
INDICATOR = "AB.CD"
COUNTRY = "KOR"
DATE_PARAM = "date"


class FakeTransport:
    """준비한 응답을 차례로 돌려주고 받은 주소를 모은다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> WorldBankClient:
    return WorldBankClient(transport=transport, limiter=RateLimiter(0.0))


def _body(rows: object) -> tuple[int, bytes]:
    meta = {"page": 1, "pages": 1, "per_page": 1000, "total": 1}
    return OK, json.dumps([meta, rows], ensure_ascii=False).encode("utf-8")


def _date_param(url: str) -> list[str]:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
    return query[DATE_PARAM]


def test_a_date_with_outer_whitespace_is_trimmed_before_the_request() -> None:
    """기간 앞뒤의 공백은 다듬고 요청을 보낸다."""
    row = {"countryiso3code": COUNTRY, "date": "2020", "value": 1}
    transport = FakeTransport([_body([row])])
    rows = _client(transport).data(INDICATOR, COUNTRY, date=" 2020 ")
    assert len(rows) == 1
    assert _date_param(transport.urls[0]) == ["2020"]


def test_a_date_range_with_outer_whitespace_is_trimmed_when_collecting(tmp_path: Path) -> None:
    """저장 함수도 기간 앞뒤의 공백을 다듬어 요청한다."""
    row = {"countryiso3code": COUNTRY, "date": "2010", "value": 1}
    transport = FakeTransport([_body([row])])
    collect_worldbank(
        tmp_path,
        INDICATOR,
        COUNTRY,
        date=" 2000:2010 ",
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert _date_param(transport.urls[0]) == ["2000:2010"]
