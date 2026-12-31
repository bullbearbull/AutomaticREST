"""아파트 매매 실거래가·단기예보 프리셋 9라운드 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.apt_trade import collect_apt_trades
from automaticrest.collect.presets.kma_forecast import village_forecast

TEST_KEY = "test-key-1234567890"


class QueueTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self.responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self.responses.pop(0)


def _forecast_page(count: int, total: int, page_no: int) -> tuple[int, bytes]:
    """단기예보 한 쪽 — `count`건이 든 JSON 응답."""
    items = [
        {
            "baseDate": "20261203",
            "baseTime": "0500",
            "category": f"T{number}",
            "fcstDate": "20261203",
            "fcstTime": "0600",
            "fcstValue": "21",
            "nx": 55,
            "ny": 127,
        }
        for number in range(count)
    ]
    body = {"items": {"item": items} if items else "", "pageNo": page_no, "totalCount": total}
    header = {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"}
    payload = {"response": {"header": header, "body": body}}
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_village_forecast_refuses_an_answer_that_came_short() -> None:
    """전체 250건이라는데 둘째 쪽이 비어 오면, 앞의 100건만 돌려주지 말고 오류여야 한다."""
    transport = QueueTransport([_forecast_page(100, 250, 1), _forecast_page(0, 250, 2)])
    with pytest.raises(ApiError, match="전체 250건이라고 했는데 100건만"):
        village_forecast(
            "20261203",
            "0500",
            55,
            127,
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert len(transport.urls) == 2


@pytest.mark.parametrize("deal_ymds", [202411, None])
def test_collect_apt_trades_refuses_month_values_that_are_not_text(
    deal_ymds: object, tmp_path: Path
) -> None:
    """숫자로 준 계약년월은 TypeError가 아니라 ValueError여야 한다."""
    transport = QueueTransport([])
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError):
        collect_apt_trades(
            out_dir,
            lawd_cd="11110",
            deal_ymds=deal_ymds,  # type: ignore[arg-type]
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
    assert not out_dir.exists()
