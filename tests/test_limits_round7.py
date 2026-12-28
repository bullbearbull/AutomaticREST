"""요청 한도 파일을 함께 고칠 때의 테스트 — 지어낸 이름과 수만 쓴다."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from automaticrest import limits as limits_module
from automaticrest.files import write_private
from automaticrest.limits import LimitStore


def test_two_programs_saving_the_same_limit_file_keep_both_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """두 프로그램이 같은 한도 파일을 함께 고쳐도 두 고침이 모두 남는다."""
    store = LimitStore()
    saved = write_private
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_once(path: Path, text: str) -> None:
        """첫 저장만 잠깐 늦춰 두 저장이 겹치게 한다."""
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            release.wait(timeout=1.0)
        saved(path, text)

    monkeypatch.setattr(limits_module, "write_private", slow_once)
    first = threading.Thread(target=store.save, args=("krx", {"day": 12345}))
    first.start()
    try:
        assert entered.wait(timeout=5.0)
        store.save("krx", {"hour": 7})
    finally:
        release.set()
        first.join(timeout=10.0)
    assert not first.is_alive()
    assert store.changed("krx") == {"day": 12345, "hour": 7}
