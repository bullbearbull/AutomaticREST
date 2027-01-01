"""FRED·세계은행 프리셋 10라운드 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.fred import FredClient
from automaticrest.collect.presets.worldbank import WorldBankClient

#: 지어낸 키 — 영문 소문자·숫자 32자.
TEST_KEY = "q7w8e9r0t1y2u3i4o5p6a7s8d9f0g1h2"


class FakeTransport:
    """준비한 응답을 차례로 돌려주고 받은 주소를 모은다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]] = ()) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _worldbank(transport: FakeTransport) -> WorldBankClient:
    return WorldBankClient(transport=transport, limiter=RateLimiter(0.0))


def test_worldbank_error_messages_do_not_repeat_given_values() -> None:
    """세계은행 입력 오류 글에 준 지표·나라·날짜 값을 되풀이하지 않는다."""
    transport = FakeTransport()
    client = _worldbank(transport)
    with pytest.raises(ValueError) as indicator_error:
        client.data("QZ SECRET99")
    assert "QZ SECRET99" not in str(indicator_error.value)
    with pytest.raises(ValueError) as country_error:
        client.data("QZ.TEST99", "QZSECRET")
    assert "QZSECRET" not in str(country_error.value)
    with pytest.raises(ValueError) as date_error:
        client.data("QZ.TEST99", "QZS", date="2099-13")
    assert "2099-13" not in str(date_error.value)
    assert transport.urls == []


@pytest.mark.parametrize(
    "date",
    ["0000", "0000:2020", "0000M01", "0000Q1", "0000M01:0000M12", "YTD:0000"],
)
def test_worldbank_year_zero_is_rejected_without_a_request(date: str) -> None:
    """연도 0000인 기간은 요청을 보내기 전에 거절한다."""
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _worldbank(transport).data("QZ.TEST99", "QZS", date=date)
    assert transport.urls == []


@pytest.mark.parametrize("call", ["observations", "search"])
def test_fred_lone_surrogate_is_a_clear_value_error(call: str) -> None:
    """짝 없는 서로게이트가 든 ID·검색어는 분명한 한국어 오류로 거절한다."""
    transport = FakeTransport()
    client = FredClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))
    with pytest.raises(ValueError) as error:
        getattr(client, call)("QZ\ud800SECRET99")
    assert type(error.value) is ValueError
    assert "SECRET99" not in str(error.value)
    assert transport.urls == []
