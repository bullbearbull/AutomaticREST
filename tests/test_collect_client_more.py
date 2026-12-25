"""Additional regression tests for the shared collection client."""

from __future__ import annotations

import threading

from automaticrest.collect.client import RateLimiter


def test_rate_limiter_serializes_waiting_threads() -> None:
    now: list[float] = [0.0]
    first_sleep = threading.Event()
    second_sleep = threading.Event()
    release_first = threading.Event()
    sleep_lock = threading.Lock()
    sleep_calls = 0
    finished: list[float] = []

    def sleep(seconds: float) -> None:
        nonlocal sleep_calls
        with sleep_lock:
            sleep_calls += 1
            call = sleep_calls
        if call == 1:
            first_sleep.set()
            if not release_first.wait(2.0):
                raise RuntimeError("first sleep was not released")
        else:
            second_sleep.set()
        now[0] += seconds

    limiter = RateLimiter(1.0, clock=lambda: now[0], sleep=sleep)
    limiter.wait()

    def request() -> None:
        limiter.wait()
        finished.append(now[0])

    first = threading.Thread(target=request)
    second = threading.Thread(target=request)
    first.start()
    assert first_sleep.wait(1.0)
    second.start()
    concurrent = second_sleep.wait(0.2)
    release_first.set()
    first.join(2.0)
    second.join(2.0)

    assert not first.is_alive()
    assert not second.is_alive()
    assert concurrent is False
    assert sorted(finished) == [1.0, 2.0]
