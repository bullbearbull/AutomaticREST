"""수집을 돌리고 요청 한도를 지키는 자리에서 찾은 버그의 회귀 테스트."""

from __future__ import annotations

import pytest

from automaticrest.connections import CONNECTIONS, Limits
from automaticrest.limits import LimitStore, RequestCounter, RequestLimitReached
from tests.conftest import FakeTime

DAY = 24 * 60 * 60


def _send_with_limit(name: str) -> None:
    """연결 하나에 요청을 보내는 것처럼 그 이름과 지금 한도로 센다."""
    connection = CONNECTIONS[name]
    RequestCounter().take(connection.counted_as("/"), LimitStore().get(name), connection.title)


def test_a_changed_limit_also_keeps_the_other_host_of_the_service(fake_time: FakeTime) -> None:
    LimitStore().save("sec", {"second": 2})
    started = fake_time.now = float(int(fake_time.now))
    sent = []
    for name in ("sec", "sec_www") * 2:
        _send_with_limit(name)
        sent.append(fake_time.now - started)
    # 한도 2건의 90%인 1건만 두 주소가 함께 쓴다.
    assert sent == pytest.approx([0.0, 1.0, 2.0, 3.0])


def test_the_limit_of_connections_counted_together_is_kept_in_one_file() -> None:
    LimitStore().save("sec_www", {"second": 2})
    assert LimitStore().get("sec") == Limits(second=2)
    assert LimitStore().get("sec_www") == Limits(second=2)
    assert LimitStore().changed("sec") == {"second": 2}
    assert LimitStore().reset("sec")
    assert LimitStore().get("sec_www") == Limits(second=9)


def test_a_pause_after_the_clock_goes_back_ends_within_a_day(fake_time: FakeTime) -> None:
    fake_time.now = float(int(fake_time.now))
    fake_time.now += 365 * DAY
    RequestCounter().pause("sample", DAY)
    fake_time.now -= 365 * DAY
    until = RequestCounter().pause("sample", 60)
    assert until <= fake_time.now + DAY + 1
    with pytest.raises(RequestLimitReached) as info:
        RequestCounter().take("sample", Limits(), "보기")
    assert info.value.retry_at is not None
    assert info.value.retry_at.timestamp() <= fake_time.now + DAY + 1
