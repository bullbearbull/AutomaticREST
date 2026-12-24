"""`automaticrest` 명령 테스트 — 연결 보기, 켜기, 끄기, 감사 로그 보기와 검사."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from automaticrest.audit import AuditLog, PieceRef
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


def test_audit_show_and_verify_before_any_record(
    fresh_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["audit", "show"]) == 0
    assert main(["audit", "verify"]) == 0
    assert capsys.readouterr().out.splitlines() == ["아직 기록이 없습니다."] * 2
    assert not fresh_home.exists()


def test_audit_show_prints_one_line_for_each_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type(monkeypatch, "y\n")
    assert main(["connection", "enable", "worldbank"]) == 0
    log = AuditLog()
    sent = log.request_started("worldbank", "api.worldbank.org", b"content")
    log.request_received(sent, 200, 12345)
    log.request_failed(sent, TimeoutError("글"))
    capsys.readouterr()
    assert main(["audit", "show"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines] == ["1", "2", "3", "4", "5"]
    assert "연결 켬  worldbank" in lines[1]
    assert "(command)" in lines[1]
    assert "요청 보냄  worldbank" in lines[2]
    assert "(python)" in lines[2]
    assert "응답 받음  worldbank  HTTP 200, 12,345바이트" in lines[3]
    assert "요청 실패  worldbank  TimeoutError" in lines[4]
    assert "글" not in lines[4]
    assert main(["audit", "show", "--limit", "1"]) == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert "감사 로그 봄" in line


def test_audit_show_names_the_piece_of_a_collection(capsys: pytest.CaptureFixture[str]) -> None:
    piece = PieceRef("worldbank_data", "run_1", 2)
    log = AuditLog()
    log.request_received(
        log.request_started("worldbank", "api.worldbank.org", b"", piece=piece), 200, 5
    )
    assert main(["audit", "show"]) == 0
    sent, received = capsys.readouterr().out.splitlines()
    assert "요청 보냄  worldbank  worldbank_data run_1 조각 2" in sent
    assert "응답 받음  worldbank  worldbank_data run_1 조각 2, HTTP 200, 5바이트" in received


@pytest.mark.parametrize("limit", ["0", "-1", "x"])
def test_audit_show_needs_a_positive_limit(limit: str) -> None:
    with pytest.raises(SystemExit) as info:
        main(["audit", "show", f"--limit={limit}"])
    assert info.value.code == 2


def test_audit_verify_reports_the_result(
    fresh_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    assert main(["audit", "verify"]) == 0
    assert "기록 2개" in capsys.readouterr().out
    (fresh_home / "config" / "audit-mark.json").unlink()
    assert main(["audit", "verify"]) == 1
    assert "확인할 수 없음" in capsys.readouterr().err
    (fresh_home / "audit" / "audit.sqlite3").write_bytes(b"not a database" * 100)
    assert main(["audit", "verify"]) == 1
    assert "읽지 못했습니다" in capsys.readouterr().err


def test_enable_reports_a_log_that_cannot_be_written(
    fresh_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fresh_home.mkdir(parents=True)
    (fresh_home / "audit").write_text("")
    _type(monkeypatch, "y\n")
    assert main(["connection", "enable", "worldbank"]) == 1
    captured = capsys.readouterr()
    assert "켰습니다" not in captured.out
    assert "감사 로그를 쓰지 못했습니다" in captured.err
    assert not ConnectionStore().is_enabled("worldbank")
