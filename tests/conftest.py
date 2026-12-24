"""여러 테스트가 함께 쓰는 픽스처."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from automaticrest import limits, outbound
from automaticrest.settings import HOME_ENV_VAR

#: 기본 정수 자릿수 제한 — 5,000자리 정수가 풀리지 않는 값.
INT_DIGIT_LIMIT = 4300


@pytest.fixture(autouse=True)
def fresh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """설정 폴더를 테스트마다 새 폴더로 바꾼다. 갓 설치한 상태와 같고, 실제 설정은 쓰지 않는다."""
    home = tmp_path / "automaticrest-home"
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    return home


class FakeTime:
    """기다리지 않는 시계. `sleep`은 기다린 시간을 적고 시각만 앞으로 옮긴다."""

    def __init__(self, now: float) -> None:
        self.now = now
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    """요청 한도를 지키려고 기다리는 자리와 다시 보내기 전에 쉬는 자리에 가짜 시계를 끼운다."""
    fake = FakeTime(time.time())
    monkeypatch.setattr(limits, "time", fake)
    monkeypatch.setattr(outbound, "time", fake)
    return fake


@pytest.fixture
def int_digit_limit() -> Iterator[None]:
    """5,000자리 정수가 풀리지 않도록 파이썬 정수 자릿수 제한을 기본값으로 맞춘다.

    제한이 없는 파이썬(3.10.7 이전)에서는 기대하는 오류가 나지 않으므로 건너뛴다.
    """
    if not hasattr(sys, "set_int_max_str_digits"):
        pytest.skip("파이썬 정수 자릿수 제한이 없는 버전입니다.")
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(INT_DIGIT_LIMIT)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(previous)
