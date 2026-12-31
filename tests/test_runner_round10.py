"""수집 한도를 고치고 되돌리는 자리에서 찾은 경합의 회귀 테스트 — 지어낸 이름과 수만 쓴다."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from automaticrest import limits as limits_module
from automaticrest.files import write_private
from automaticrest.limits import LimitStore


def test_a_reset_waits_for_a_save_in_progress_and_still_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """저장이 한도 파일을 쓰는 동안의 reset도 저장이 끝난 뒤에 지워, reset이 묻히지 않는다."""
    store = LimitStore()
    saved = write_private
    entered = threading.Event()
    release = threading.Event()

    def slow_once(path: Path, text: str) -> None:
        """저장이 잠금을 잡은 채 한도 파일을 쓰는 도중에 멈춘다."""
        entered.set()
        release.wait(timeout=5.0)
        saved(path, text)

    monkeypatch.setattr(limits_module, "write_private", slow_once)
    saver = threading.Thread(target=store.save, args=("krx", {"day": 12345}))
    saver.start()
    removed: list[bool] = []
    resetter = threading.Thread(target=lambda: removed.append(store.reset("krx")))
    try:
        assert entered.wait(timeout=5.0)
        resetter.start()
        # 저장이 끝나기 전에는 reset이 끝나면 안 된다. 예전 코드는 잠금 없이 바로 끝났다.
        resetter.join(timeout=0.5)
        assert resetter.is_alive(), "한도 저장이 아직 도는데 reset이 먼저 끝났습니다."
    finally:
        release.set()
        saver.join(timeout=10.0)
        resetter.join(timeout=10.0)
    assert not saver.is_alive() and not resetter.is_alive()
    assert removed == [True]
    assert store.changed("krx") == {}


def test_a_reset_without_any_limit_file_leaves_no_folder(fresh_home: Path) -> None:
    """지울 한도가 없으면 reset은 거짓이고 설정 폴더도 만들지 않는다."""
    assert LimitStore().reset("krx") is False
    assert not fresh_home.exists()
