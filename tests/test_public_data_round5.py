"""공공데이터 프리셋 round5 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.apt_trade import apt_trades
from automaticrest.collect.presets.kma_forecast import village_forecast

TEST_KEY = "test-key-1234567890"


class QueueTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        """주소만 기록하고 준비한 응답을 돌려준다."""
        self.urls.append(url)
        return self.responses.pop(0)


def _apt_transport() -> QueueTransport:
    """거래 한 건이 든 XML 응답 전송을 만든다."""
    xml = (
        "<response><header><resultCode>000</resultCode></header>"
        "<body><items><item><aptNm>가나다아파트</aptNm></item></items>"
        "<totalCount>1</totalCount></body></response>"
    )
    return QueueTransport([(200, xml.encode("utf-8"))])


def _kma_transport() -> QueueTransport:
    """예보 한 건이 든 JSON 응답 전송을 만든다."""
    payload = {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "OK"},
            "body": {
                "items": {"item": [{"category": "TMP", "fcstValue": "21"}]},
                "totalCount": 1,
            },
        }
    }
    return QueueTransport([(200, json.dumps(payload).encode("utf-8"))])


def test_apt_trades_rejects_non_string_codes_with_value_error() -> None:
    """숫자로 준 지역코드·계약년월은 AttributeError가 아니라 ValueError여야 한다."""
    transport = _apt_transport()
    with pytest.raises(ValueError):
        apt_trades(11110, "202411", api_key=TEST_KEY, transport=transport)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        apt_trades("11110", 202411, api_key=TEST_KEY, transport=transport)  # type: ignore[arg-type]
    assert transport.urls == []


def test_village_forecast_rejects_non_string_date_time_with_value_error() -> None:
    """숫자로 준 발표일자·발표시각은 AttributeError가 아니라 ValueError여야 한다."""
    transport = _kma_transport()
    with pytest.raises(ValueError):
        village_forecast(20261203, "0500", 55, 127, api_key=TEST_KEY, transport=transport)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        village_forecast("20261203", 500, 55, 127, api_key=TEST_KEY, transport=transport)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        village_forecast("20261203", "0500", 55.0, 127, api_key=TEST_KEY, transport=transport)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize(("nx", "ny"), [(0, 127), (55, 0), (150, 127), (55, 254)])
def test_village_forecast_rejects_a_grid_outside_the_map(nx: int, ny: int) -> None:
    """격자 밖 좌표는 빈 예보를 조용히 받지 말고 요청 전에 거절해야 한다."""
    transport = _kma_transport()
    with pytest.raises(ValueError):
        village_forecast(
            "20261203",
            "0500",
            nx,
            ny,
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []


def test_apt_trades_rejects_year_zero() -> None:
    """연도 0000인 계약년월은 달력에 없는 달이라 요청 전에 거절해야 한다."""
    transport = _apt_transport()
    with pytest.raises(ValueError):
        apt_trades("11110", "000011", api_key=TEST_KEY, transport=transport)
    assert transport.urls == []
