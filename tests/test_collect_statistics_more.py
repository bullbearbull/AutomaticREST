"""ECOS·KOSIS 추가 경계 조건을 가짜 전송으로만 시험한다."""

from __future__ import annotations

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.ecos import EcosClient


class RecordingTransport:
    """보낸 주소만 모으고 ECOS의 날짜 형식 오류를 흉내 낸다."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return 200, b'{"RESULT":{"CODE":"ERROR-101","MESSAGE":"bad period"}}'


def _client(transport: RecordingTransport) -> EcosClient:
    return EcosClient("test-key", transport=transport, limiter=RateLimiter(0.0))


@pytest.mark.parametrize(
    ("cycle", "period"),
    [
        ("A", "\uff12\uff10\uff12\uff14"),
        ("S", "\uff12\uff10\uff12\uff14S1"),
        ("Q", "\uff12\uff10\uff12\uff14Q1"),
        ("M", "\uff12\uff10\uff12\uff14\uff10\uff11"),
        ("SM", "\uff12\uff10\uff12\uff14\uff10\uff11S1"),
        ("D", "\uff12\uff10\uff12\uff14\uff10\uff11\uff10\uff11"),
    ],
)
def test_ecos_rejects_non_ascii_period_digits_before_request(cycle: str, period: str) -> None:
    transport = RecordingTransport()
    with pytest.raises(ValueError):
        _client(transport).statistic_search("722Y001", cycle, period, period)
    assert transport.urls == []
