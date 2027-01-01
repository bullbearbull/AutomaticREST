"""여러 테스트가 함께 쓰는 픽스처."""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

import pytest

from automaticrest import keys, limits, outbound
from automaticrest.collect.client import Transport, urllib_transport
from automaticrest.collect.presets import openfiscal
from automaticrest.keychain import KeychainLockedError
from automaticrest.outbound import Outbound
from automaticrest.settings import HOME_ENV_VAR

#: 기본 정수 자릿수 제한 — 5,000자리 정수가 풀리지 않는 값.
INT_DIGIT_LIMIT = 4300


def openfiscal_request(key: str, transport: Transport | None, year: str = "2026") -> object:
    """열린재정에 요청을 한 번 보내 응답을 읽는다. 클라이언트를 거치지 않고 직접 보낸다."""
    send = urllib_transport if transport is None else transport
    pairs = {openfiscal.KEY_PARAM: key, "Type": "json", "pIndex": 1, "pSize": 100, "FSCL_YY": year}
    url = f"{openfiscal.BASE_URL}/ExpenditureBudgetInit5?{urllib.parse.urlencode(pairs)}"
    _status, body = send(url, 10.0)
    return json.loads(body)


def database_request(key: str, out: Outbound) -> object:
    """데이터베이스 서버로 조각을 보내는 자리에 요청 하나를 보낸다."""
    headers = {"Authorization": f"Bearer {key}"}
    return out.post("/v1/batches/pieces", b'{"zebra777":1}\n', 5.0, headers)


@pytest.fixture(autouse=True)
def fresh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """설정 폴더를 테스트마다 새 폴더로 바꾼다. 갓 설치한 상태와 같고, 실제 설정은 쓰지 않는다."""
    home = tmp_path / "automaticrest-home"
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    return home


class FakeKeychain:
    """메모리에만 있는 키체인. `locked`면 맥처럼 창 없이는 읽고 쓰지 못하게 한다."""

    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}
        self.locked = False
        #: 창에서 사람이 누르는 것 — "항상 허용", "허용", "거부".
        self.answer = "항상 허용"
        self.windows = 0

    def open(self, account: str) -> FakeVault:
        # 윈도우의 realpath는 경로를 푸는 사이에 상위 폴더가 생기면 앞에 \\?\를 남긴다. 진짜
        # 키체인은 맥에만 있으므로, 여기서만 떼어 같은 폴더가 늘 같은 항목이 되게 한다.
        return FakeVault(self, account.removeprefix("\\\\?\\"))


class FakeVault:
    """가짜 키체인의 항목 하나."""

    def __init__(self, keychain: FakeKeychain, account: str) -> None:
        self._keychain = keychain
        self._account = account

    def read(self, *, ask: bool = False) -> bytes | None:
        found = self._keychain.items.get(self._account)
        if found is not None and self._keychain.locked:
            if ask:
                self._keychain.windows += 1
                self._keychain.locked = self._keychain.answer != "항상 허용"
            if not ask or self._keychain.answer == "거부":
                raise KeychainLockedError("-25308")
        return found

    def write(self, data: bytes) -> None:
        self._keychain.items[self._account] = data

    def delete(self) -> None:
        self._keychain.items.pop(self._account, None)


@pytest.fixture(autouse=True)
def no_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    """맥에서 시험해도 사람의 키체인을 쓰지 않는다. 키는 설정 폴더의 파일에 둔다."""
    monkeypatch.setattr(keys, "open_keychain", lambda _account: None)
    monkeypatch.setattr(keys, "_SEEN", {})


@pytest.fixture
def keychain(no_keychain: None, monkeypatch: pytest.MonkeyPatch) -> FakeKeychain:
    """맥에서처럼 키를 키체인에 두게 한다. 키체인은 메모리에만 있는 가짜다."""
    fake = FakeKeychain()
    monkeypatch.setattr(keys, "open_keychain", fake.open)
    return fake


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
