"""`automaticrest` 명령 테스트 — 연결 보기, 켜기, 끄기."""

from __future__ import annotations

import io

import pytest

from automaticrest.cli import main
from automaticrest.connections import CONNECTIONS, ConnectionStore


class _Terminal(io.StringIO):
    """터미널로 보이는 표준 입력."""

    def isatty(self) -> bool:
        return True


def _type(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """터미널에서 `text`를 입력한 것처럼 한다."""
    monkeypatch.setattr("sys.stdin", _Terminal(text))


def test_list_shows_every_connection_as_off(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["connection", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[:2] for line in lines] == [["꺼짐", name] for name in CONNECTIONS]


@pytest.mark.parametrize("answer", ["y\n", "Yes\n", " y \n"])
def test_enable_turns_on_one_connection_after_a_yes(
    answer: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type(monkeypatch, answer)
    assert main(["connection", "enable", "worldbank"]) == 0
    assert "api.worldbank.org" in capsys.readouterr().out
    store = ConnectionStore()
    assert [name for name in CONNECTIONS if store.is_enabled(name)] == ["worldbank"]


@pytest.mark.parametrize("answer", ["", "\n", "n\n", "worldbank\n"])
def test_enable_needs_a_yes(answer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _type(monkeypatch, answer)
    assert main(["connection", "enable", "worldbank"]) == 1
    assert not ConnectionStore().is_enabled("worldbank")


def test_enable_needs_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert main(["connection", "enable", "worldbank"]) == 1
    assert "터미널" in capsys.readouterr().err
    assert not ConnectionStore().is_enabled("worldbank")


def test_disable_turns_the_connection_off_without_asking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ConnectionStore().enable("worldbank")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["connection", "disable", "worldbank"]) == 0
    assert not ConnectionStore().is_enabled("worldbank")


def test_a_failed_change_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")

    def fail(_store: ConnectionStore, _name: str) -> None:
        raise PermissionError("쓸 수 없음")

    monkeypatch.setattr(ConnectionStore, "disable", fail)
    assert main(["connection", "disable", "worldbank"]) == 1
    captured = capsys.readouterr()
    assert "껐습니다" not in captured.out
    assert "쓸 수 없음" in captured.err


def test_an_unknown_connection_is_rejected() -> None:
    with pytest.raises(SystemExit) as info:
        main(["connection", "enable", "example"])
    assert info.value.code == 2
