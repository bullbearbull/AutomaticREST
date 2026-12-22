"""여러 테스트가 함께 쓰는 픽스처."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from automaticrest.settings import HOME_ENV_VAR

#: 기본 정수 자릿수 제한 — 5,000자리 정수가 풀리지 않는 값.
INT_DIGIT_LIMIT = 4300


@pytest.fixture(autouse=True)
def fresh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """설정 폴더를 테스트마다 새 폴더로 바꾼다. 갓 설치한 상태와 같고, 실제 설정은 쓰지 않는다."""
    home = tmp_path / "automaticrest-home"
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    return home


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
