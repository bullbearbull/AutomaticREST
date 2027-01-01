"""열린재정 프리셋 1차 버그 수정 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets import openfiscal
from automaticrest.collect.presets.openfiscal import OpenFiscalClient

TEST_KEY = "test-key-1234567890"
API = openfiscal.REVENUE_STRUCTURE


def _page(rows: list[dict[str, Any]], total: int, api: str = API) -> dict[str, Any]:
    return {
        api: [
            {
                "head": [
                    {"list_total_count": total},
                    {"RESULT": {"CODE": "INFO-000", "MESSAGE": "정상 처리되었습니다."}},
                ]
            },
            {"row": rows},
        ]
    }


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


def _client(transport: FakeTransport) -> OpenFiscalClient:
    return OpenFiscalClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def test_a_utf8_bom_body_is_read() -> None:
    row = {"ACNT_YR": "2024", "SUM_AMT": "1,000"}
    body = b"\xef\xbb\xbf" + json.dumps(_page([row], 1), ensure_ascii=False).encode("utf-8")
    transport = FakeTransport([(201, body)])
    assert _client(transport).rows(API, ACNT_YR="2024") == [row]


def test_a_negative_total_count_raises() -> None:
    row = {"ACNT_YR": "2024", "SUM_AMT": "1,000"}
    body = json.dumps(_page([row], -1), ensure_ascii=False).encode("utf-8")
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "invalid-response"


@pytest.mark.parametrize("year", ["202", "20245", "abcd", "\uff12\uff10\uff12\uff14"])
def test_a_year_that_is_not_four_ascii_digits_is_refused(year: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).rows(API, ACNT_YR=year)
    assert transport.urls == []


def test_a_one_digit_month_is_sent_as_two_digits() -> None:
    api = openfiscal.SPENDING_OF_PROGRAMS
    body = json.dumps(_page([], 0, api=api), ensure_ascii=False).encode("utf-8")
    transport = FakeTransport([(200, body)])
    _client(transport).rows(api, FSCL_YY="2024", EXE_M="1", OFFC_CD="069")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(transport.urls[0]).query)
    assert query["EXE_M"] == ["01"]


@pytest.mark.parametrize("month", ["0", "00", "13", "ab"])
def test_a_month_outside_the_calendar_is_refused(month: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).rows(
            openfiscal.SPENDING_OF_PROGRAMS, FSCL_YY="2024", EXE_M=month, OFFC_CD="069"
        )
    assert transport.urls == []
