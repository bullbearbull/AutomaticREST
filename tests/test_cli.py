"""`automaticrest` 명령 테스트 — 연결, 키, 데이터셋, 수집, 결과, 감사 로그, JSON과 종료 코드."""

from __future__ import annotations

import csv
import getpass
import io
import json
import os
import shlex
import socket
import ssl
import subprocess
import sys
import urllib.error
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest import keys, outbound
from automaticrest.audit import AuditLog, PieceRef
from automaticrest.catalog import CATALOG
from automaticrest.cli import main
from automaticrest.collect.client import ApiLimitExceeded
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.keys import KeyDetails, KeyStore
from automaticrest.load import DataStore
from automaticrest.runner import collect
from tests.conftest import FakeKeychain, FakeTime
from tests.fake_apis import FakeApis

KEY = "abcdefghij0123456789abcdefghij01"
CONTACT = "someone@example.com"
#: 키 없이 모을 수 있는 수집.
POPULATION = ["collect", "worldbank_data", "--indicators", "SP.POP.TOTL"]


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


@pytest.fixture
def apis(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """모든 서비스의 대역을 출구에 끼우고, 환경 변수의 키를 지운다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    return fake


def _type_key(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """터미널에서 키를 입력한 것처럼 한다."""
    _type(monkeypatch, "")
    monkeypatch.setattr("getpass.getpass", lambda _prompt: key)


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """표준 출력에 있는 JSON 하나."""
    found: dict[str, Any] = json.loads(capsys.readouterr().out)
    return found


def test_key_set_status_and_remove(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, KEY)
    assert main(["key", "set", "krx"]) == 0
    shown = capsys.readouterr().out
    assert "비상업적" in shown
    assert "****ij01" in shown
    assert KeyStore().require("krx") == KEY
    assert main(["key", "status"]) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert list(lines) == list(CONNECTIONS)
    assert "****ij01  파일(암호화하지 않음)" in lines["krx"]
    assert "없음" in lines["ecos"]
    assert "필요 없음" in lines["worldbank"]
    assert main(["key", "remove", "krx"]) == 0
    assert "지웠습니다" in capsys.readouterr().out
    assert main(["key", "remove", "krx"]) == 0
    assert "보관하고 있지 않습니다" in capsys.readouterr().out
    assert KeyStore().find("krx") is None


def test_the_law_key_is_hidden_completely(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AUTOMATICREST_LAW_OC", "someone_long")
    assert main(["key", "status", "law", "--json"]) == 0
    assert _json(capsys)["keys"] == [
        {
            "connection": "law",
            "address": "https://www.law.go.kr",
            "required": True,
            "environment_variable": "AUTOMATICREST_LAW_OC",
            "source": "environment",
            "encrypted": False,
            "masked": "****",
            "issued_on": None,
            "expires_on": None,
            "days_left": None,
            "memo": "",
        }
    ]


def test_the_sec_contact_is_called_a_contact(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, CONTACT)
    assert main(["key", "set", "sec"]) == 0
    shown = capsys.readouterr().out
    assert "이메일을 요청마다 SEC에 보냅니다" in shown
    assert "미국 SEC EDGAR 연락처를 보관했습니다: ****\n" in shown
    _type_key(monkeypatch, KEY)
    assert main(["key", "set", "sec"]) == 2
    assert "연락처는" in capsys.readouterr().err
    assert KeyStore().require("sec") == CONTACT
    assert main(["key", "remove", "sec"]) == 0
    assert "미국 SEC EDGAR 연락처를 지웠습니다" in capsys.readouterr().out


def test_the_sec_connections_share_one_contact(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, CONTACT)
    assert main(["key", "set", "sec_www"]) == 0
    assert "미국 SEC EDGAR 연락처를 보관했습니다: ****\n" in capsys.readouterr().out
    assert main(["key", "status", "--json"]) == 0
    found = {key["connection"]: key["source"] for key in _json(capsys)["keys"]}
    assert (found["sec"], found["sec_www"]) == ("file", "file")
    assert main(["key", "remove", "sec_www"]) == 0
    assert "미국 SEC EDGAR 연락처를 지웠습니다" in capsys.readouterr().out
    assert KeyStore().find("sec") is None


@pytest.mark.parametrize("name", ["krx", "sec"])
def test_key_set_tells_where_to_get_the_key(
    name: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, CONTACT if name == "sec" else KEY)
    assert main(["key", "set", name, "--json"]) == 0
    output = capsys.readouterr()
    connection = CONNECTIONS[name]
    assert connection.signup_note in output.err
    assert (f"받는 곳: {connection.signup_url}" in output.err) == (name == "krx")


def test_key_set_says_that_the_environment_comes_first(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AUTOMATICREST_ECOS_API_KEY", "other-key-0001")
    _type_key(monkeypatch, KEY)
    assert main(["key", "set", "ecos"]) == 0
    assert "먼저 씁니다" in capsys.readouterr().err


def test_key_set_needs_a_terminal(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{KEY}\n"))
    assert main(["key", "set", "ecos"]) == 1
    assert "터미널" in capsys.readouterr().err
    assert KeyStore().find("ecos") is None


def test_key_set_needs_a_terminal_that_can_hide_the_key(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def shown(_prompt: str) -> str:
        warnings.warn("입력을 가릴 수 없음", getpass.GetPassWarning, stacklevel=2)
        return KEY

    _type(monkeypatch, "")
    monkeypatch.setattr("getpass.getpass", shown)
    assert main(["key", "set", "ecos"]) == 1
    assert "가릴 수 없는 터미널" in capsys.readouterr().err
    assert KeyStore().find("ecos") is None


@pytest.mark.parametrize("typed", ["", "  "])
def test_an_empty_key_changes_nothing(
    typed: str,
    apis: FakeApis,
    fresh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _type_key(monkeypatch, typed)
    assert main(["key", "set", "ecos"]) == 1
    assert "넣지 않았습니다" in capsys.readouterr().out
    assert not fresh_home.exists()


def test_key_set_does_not_ask_when_no_key_is_needed(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, KEY)
    assert main(["key", "set", "worldbank"]) == 2
    assert "필요 없습니다" in capsys.readouterr().err


def test_key_set_keeps_dates_and_tells_how_to_add_them(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type_key(monkeypatch, KEY)
    assert main(["key", "set", "kosis"]) == 0
    shown = capsys.readouterr().err
    assert "승인받은 날부터 2년" in shown
    assert "automaticrest key note kosis --expires" in shown
    dates = ["--issued", "2026-12-01", "--expires", "2099-12-01", "--memo", "회사 계정"]
    assert main(["key", "set", "kosis", *dates]) == 0
    assert "key note" not in capsys.readouterr().err
    assert main(["key", "status", "kosis"]) == 0
    line = capsys.readouterr().out
    assert "https://kosis.kr" in line
    assert "발급 2026-12-01, 만료 2099-12-01(" in line
    assert "일 남음), 메모: 회사 계정" in line
    _type_key(monkeypatch, CONTACT)
    assert main(["key", "set", "sec"]) == 0
    assert "만료일" not in capsys.readouterr().err


def test_key_note_changes_only_what_is_given(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    KeyStore().save("ecos", KEY, KeyDetails(date(2026, 12, 1), date(2028, 12, 1), "메모"))
    assert main(["key", "note", "ecos", "--expires", "2030-12-01"]) == 0
    assert "발급 2026-12-01, 만료 2030-12-01(" in capsys.readouterr().out
    assert main(["key", "note", "ecos", "--issued", "none", "--memo", "", "--json"]) == 0
    found = _json(capsys)
    assert (found["issued_on"], found["expires_on"], found["memo"]) == (None, "2030-12-01", "")
    assert KeyStore().require("ecos") == KEY
    assert main(["key", "note", "ecos"]) == 2
    assert "--expires" in capsys.readouterr().err
    assert main(["key", "note", "kosis", "--memo", "메모"]) == 2
    assert "보관하고 있지 않습니다" in capsys.readouterr().err
    assert main(["key", "note", "ecos", "--memo", f"키 {KEY}"]) == 2
    output = capsys.readouterr()
    assert "키를 적지" in output.err
    assert KEY not in output.out + output.err
    with pytest.raises(SystemExit):
        main(["key", "note", "ecos", "--expires", "내년"])
    assert "2026-12-31 모양" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("days", "expected", "urgent"),
    [
        (31, None, False),
        (30, "30일 남았습니다", False),
        (7, "7일 남았습니다", True),
        (-1, "지났습니다", False),
    ],
)
def test_a_key_that_expires_soon_is_told_but_still_used(
    days: int,
    expected: str | None,
    urgent: bool,
    apis: FakeApis,
    capsys: pytest.CaptureFixture[str],
) -> None:
    KeyStore().save("ecos", KEY, KeyDetails(expires_on=date.today() + timedelta(days=days)))
    ConnectionStore().enable("ecos")
    example = ["collect", "ecos_table"]
    for args in (example, ["key", "status"]):
        assert main(args) == 0
        shown = capsys.readouterr().err
        assert ("만료일" in shown) == (expected is not None)
        assert (expected or "") in shown
        assert ("지금 사이트에서" in shown) == urgent


def test_keys_move_from_files_to_the_keychain(
    apis: FakeApis,
    fresh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    KeyStore().save("ecos", KEY)
    fake = FakeKeychain()
    monkeypatch.setattr(keys, "open_keychain", fake.open)
    assert main(["key", "status"]) == 0
    output = capsys.readouterr()
    assert "****ij01  파일(암호화하지 않음)" in output.out
    assert "automaticrest key move" in output.err

    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert main(["key", "move"]) == 1
    assert "터미널" in capsys.readouterr().err
    _type(monkeypatch, "n\n")
    assert main(["key", "move"]) == 1
    assert "예전 버전의 automaticrest는" in capsys.readouterr().out
    assert KeyStore().files() == ["ecos"]
    _type(monkeypatch, "y\n")
    assert main(["key", "move"]) == 0
    output = capsys.readouterr()
    assert "키체인으로 옮겼습니다: ecos" in output.out
    assert "백업" in output.err
    assert main(["key", "move"]) == 0
    assert "옮길 키가 없습니다" in capsys.readouterr().out

    assert main(["key", "status", "ecos", "--json"]) == 0
    [found] = _json(capsys)["keys"]
    assert (found["source"], found["encrypted"]) == ("keychain", True)
    assert main(["audit", "show"]) == 0
    assert "키를 키체인으로 옮김  ecos" in capsys.readouterr().out


def test_a_new_key_tells_that_the_old_file_goes_away(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setattr(keys, "open_keychain", FakeKeychain().open)
    _type_key(monkeypatch, "")
    assert main(["key", "set", "ecos"]) == 1
    assert "예전 키 파일을 지웁니다" in capsys.readouterr().out
    assert KeyStore().files() == ["ecos"]


def test_a_locked_keychain_tells_what_to_do(
    apis: FakeApis,
    keychain: FakeKeychain,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    KeyStore().save("ecos", KEY)
    ConnectionStore().enable("ecos")
    keychain.locked = True
    example = ["collect", "ecos_table"]
    assert main([*example, "--json"]) == 1
    error = _json(capsys)["error"]
    assert error["name"] == "KeyLockedError"
    assert "automaticrest key allow" in error["message"]
    assert main(["key", "status"]) == 1
    assert capsys.readouterr().err.count("automaticrest key allow") == 1
    assert (apis.requests, keychain.windows) == ([], 0)

    assert main(["key", "allow"]) == 0
    assert "읽을 수 있습니다" in capsys.readouterr().out
    assert keychain.windows == 1
    assert main(example) == 0


def test_key_move_and_allow_are_only_for_a_mac(capsys: pytest.CaptureFixture[str]) -> None:
    KeyStore().save("ecos", KEY)
    assert main(["key", "move"]) == 2
    assert main(["key", "allow"]) == 2
    assert capsys.readouterr().err.count("맥에") == 2
    assert KeyStore().require("ecos") == KEY


def test_dataset_list_shows_every_dataset(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["dataset", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines] == list(CATALOG)
    assert main(["dataset", "list", "--connection", "worldbank", "--json"]) == 0
    names = [item["name"] for item in _json(capsys)["datasets"]]
    assert names == ["worldbank_data", "worldbank_indicator", "worldbank_country"]


@pytest.mark.parametrize("dataset", list(CATALOG))
def test_the_example_of_a_description_can_be_run(
    dataset: str, apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["dataset", "describe", dataset]) == 0
    assert "예: automaticrest collect" in capsys.readouterr().out
    assert main(["dataset", "describe", dataset, "--json"]) == 0
    found = _json(capsys)
    connection = CONNECTIONS[found["connection"]]
    assert found["terms"] == connection.terms
    for name in found["connections"]:
        ConnectionStore().enable(name)
    if connection.key_env is not None:
        KeyStore().save(connection.name, CONTACT if connection.key_label == "연락처" else KEY)
    assert main(shlex.split(found["example"])[1:]) == 0


def test_collect_show_and_export(
    apis: FakeApis, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    args = [*POPULATION, "NY.GDP.MKTP.CD", "--countries", "KOR"]
    assert main(args) == 0
    output = capsys.readouterr()
    assert "받은 행 2개(새 행 2, 바뀐 행 0, 그대로인 행 0)" in output.out
    assert output.err.splitlines() == [
        "1/2 저장함: 받은 행 1개(새 행 1, 바뀐 행 0, 그대로인 행 0)",
        "2/2 저장함: 받은 행 1개(새 행 1, 바뀐 행 0, 그대로인 행 0)",
    ]
    assert main(args) == 0
    assert "받은 행 2개(새 행 0, 바뀐 행 0, 그대로인 행 2)" in capsys.readouterr().out

    assert main(["run", "show", "--limit", "1"]) == 0
    shown = capsys.readouterr().out
    assert "worldbank_data  조각 2/2" in shown
    assert '"countries": ["KOR"]' in shown

    assert main(["data", "show", "worldbank_data", "--limit", "1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "[1]"
    assert "  value: 51751065" in lines
    assert "[2]" not in lines

    path = tmp_path / "out" / "population.csv"
    assert main(["data", "export", "worldbank_data", str(path)]) == 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["indicator_id"] for row in rows] == ["NY.GDP.MKTP.CD", "SP.POP.TOTL"]
    capsys.readouterr()
    path.write_text("내 파일", encoding="utf-8")
    assert main(["data", "export", "worldbank_data", str(path)]) == 1
    assert "--overwrite" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == "내 파일"
    assert main(["data", "export", "worldbank_data", str(path), "--overwrite"]) == 0
    assert "SP.POP.TOTL" in path.read_text(encoding="utf-8-sig")


def test_requests_are_recorded_with_who_started_them(apis: FakeApis) -> None:
    ConnectionStore().enable("worldbank")
    assert main(POPULATION) == 0
    collect(CATALOG["worldbank_country"].plan({}))
    bodies = [json.loads(record.body) for record in AuditLog().read(100)]
    found = [(body["actor"]["via"], body["result"]) for body in bodies if "run_id" in body]
    assert found == [
        ("command", "sending"),
        ("command", "received"),
        ("python", "sending"),
        ("python", "received"),
    ]


def test_every_command_writes_one_json(
    apis: FakeApis,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _type(monkeypatch, "y\n")
    commands: list[tuple[list[str], str]] = [
        (["connection", "enable", "worldbank"], "enabled"),
        (["connection", "enable", "worldbank"], "enabled"),
        (["connection", "list"], "connections"),
        (["key", "status"], "keys"),
        (["key", "remove", "ecos"], "removed"),
        (["limit", "show"], "limits"),
        (["limit", "set", "krx", "--day", "none"], "day"),
        (["limit", "reset", "krx"], "day"),
        (["dataset", "list"], "datasets"),
        (["dataset", "describe", "worldbank_data"], "conditions"),
        (["run", "show"], "runs"),
        (POPULATION, "run_id"),
        (["run", "show"], "runs"),
        (["data", "show", "worldbank_data"], "rows"),
        (["data", "export", "worldbank_data", str(tmp_path / "a.csv")], "path"),
        (["connection", "disable", "worldbank"], "enabled"),
        (["audit", "show"], "records"),
        (["audit", "verify"], "count"),
    ]
    for args, name in commands:
        assert main([*args, "--json"]) == 0
        found = _json(capsys)
        assert found["ok"] is True
        assert name in found
    assert main(["run", "show", "--json"]) == 0
    (record,) = _json(capsys)["runs"]
    assert record["conditions"] == {"indicators": ["SP.POP.TOTL"]}
    assert (record["pieces_done"], record["received"], record["added"]) == (1, 1, 1)


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_exit_codes(
    as_json: bool,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def ends(args: list[str], code: int, name: str) -> None:
        assert main([*args, *(["--json"] if as_json else [])]) == code
        output = capsys.readouterr()
        if as_json:
            found = json.loads(output.out)
            assert (found["ok"], found["error"]["name"]) == (False, name)
            assert found["error"]["message"]
        else:
            assert output.out == ""
            assert output.err

    ends(POPULATION, 3, "ConnectionDisabledError")
    ends(["collect", "ecos_key_statistic"], 4, "MissingApiKeyError")
    ends(["collect", "worldbank_data"], 2, "ValueError")
    ends(["data", "show", "ecos_item"], 1, "LoadError")
    ConnectionStore().enable("worldbank")
    apis.failing = True
    ends(POPULATION, 1, "ApiError")
    apis.error = lambda _note: ApiLimitExceeded("worldbank", "429", "한도 초과")
    ends(POPULATION, 5, "ApiLimitExceeded")
    apis.error = lambda _note: KeyboardInterrupt()
    ends(POPULATION, 130, "Interrupted")
    monkeypatch.setattr("sys.stdin", io.StringIO())
    ends(["key", "set", "ecos"], 1, "TerminalRequired")
    ends(["connection", "enable", "ecos"], 1, "TerminalRequired")


def test_a_refusal_is_an_error_in_json(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _type(monkeypatch, "n\n")
    assert main(["connection", "enable", "worldbank", "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["error"]["name"] == "Declined"
    assert "[y/N]" in output.err


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["collect"],
        ["collect", "unknown"],
        ["collect", "fred_series", "--text"],
        ["collect", "fred_series", "--tex", "gdp"],
        ["connection", "enable"],
        ["data", "show", "unknown"],
        ["audit", "show", "--limit", "x"],
    ],
    ids=" ".join,
)
def test_a_wrong_command_is_an_error_in_json(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        main([*args, "--json"])
    assert info.value.code == 2
    assert _json(capsys)["error"]["name"] == "UsageError"
    with pytest.raises(SystemExit) as info:
        main(args)
    assert info.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err


def test_pieces_finished_before_a_failure_are_kept(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    args = [*POPULATION, "NY.GDP.MKTP.CD"]
    respond = apis.open

    def fail_second(request: Any, timeout: float) -> Any:
        apis.failing = len(apis.requests) == 1
        return respond(request, timeout)

    apis.open = fail_second  # type: ignore[method-assign]
    assert main(args) == 1
    assert "조각 2개 가운데 1개까지는 저장했습니다" in capsys.readouterr().err
    (record,) = DataStore().runs(10)
    assert (record.pieces_done, record.piece_count) == (1, 2)


def _stop_after_one(apis: FakeApis, capsys: pytest.CaptureFixture[str]) -> str:
    """조각 셋 가운데 하나만 받고 하루 한도에 닿은 수집의 번호."""
    ConnectionStore().enable("worldbank")
    assert main(["limit", "set", "worldbank", "--day", "1"]) == 0
    assert main([*POPULATION, "NY.GDP.MKTP.CD", "SP.POP.TOTL.FE.IN"]) == 5
    (record,) = DataStore().runs(10)
    assert (record.pieces_done, record.piece_count) == (1, 3)
    assert len(apis.requests) == 1
    assert f"automaticrest run resume {record.run_id}" in capsys.readouterr().err
    return record.run_id


@pytest.mark.parametrize("named", [False, True], ids=["last", "named"])
def test_a_run_stopped_at_the_limit_can_be_resumed(
    named: bool, apis: FakeApis, fake_time: FakeTime, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = _stop_after_one(apis, capsys)
    args = ["run", "resume", *([run_id] if named else [])]
    assert main([*args, "--json"]) == 5
    output = capsys.readouterr()
    found = json.loads(output.out)
    assert (found["ok"], found["run_id"]) == (False, run_id)
    assert found["error"]["name"] == "RequestLimitReached"
    retry_at = datetime.fromisoformat(found["error"]["retry_at"])
    assert 0 < retry_at.timestamp() - fake_time.now <= 24 * 60 * 60 + 1
    assert f"{retry_at.astimezone():%Y-%m-%d %H:%M:%S}" in found["error"]["message"]
    assert "조각 3개 가운데 1개까지는 저장했습니다" in output.err

    assert main(["limit", "reset", "worldbank"]) == 0
    capsys.readouterr()
    assert main(args) == 0
    output = capsys.readouterr()
    assert "받은 행 2개(새 행 2, 바뀐 행 0, 그대로인 행 0)" in output.out
    assert run_id in output.out
    assert [line.split()[0] for line in output.err.splitlines()] == ["이어받습니다:", "2/3", "3/3"]
    assert len(apis.requests) == 3

    assert main(["run", "resume", run_id, "--json"]) == 0
    found = _json(capsys)
    assert (found["pieces_skipped"], found["piece_count"], found["received"]) == (3, 3, 0)
    assert main(["run", "resume", run_id]) == 0
    assert "이미 끝난 수집입니다" in capsys.readouterr().out
    assert len(apis.requests) == 3
    assert main(["run", "resume"]) == 1
    assert "이어받을 수집이 없습니다" in capsys.readouterr().err
    assert main(["run", "resume", "run_0"]) == 2
    assert "그런 번호의 수집이 없습니다" in capsys.readouterr().err


def test_a_running_run_is_not_resumed(apis: FakeApis, capsys: pytest.CaptureFixture[str]) -> None:
    run_id = _stop_after_one(apis, capsys)
    assert main(["limit", "reset", "worldbank"]) == 0
    capsys.readouterr()
    with DataStore().running(run_id):
        assert main(["run", "resume"]) == 1
        assert "지금 돌고 있습니다" in capsys.readouterr().err
        assert main(["run", "resume", run_id, "--json"]) == 1
        output = capsys.readouterr()
        assert json.loads(output.out)["error"]["name"] == "RunInUseError"
        assert "automaticrest run resume" not in output.err
    assert len(apis.requests) == 1
    assert main(["run", "resume"]) == 0
    assert len(apis.requests) == 3


def test_an_answer_over_the_limit_tells_when_to_try_again(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    apis.status = 429
    assert main([*POPULATION, "--json"]) == 5
    error = _json(capsys)["error"]
    assert error["name"] == "ApiLimitExceeded"
    assert "retry_at" not in error


def test_a_certificate_error_tells_what_to_do(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    apis.error = lambda note: urllib.error.URLError(ssl.SSLCertVerificationError(1, note))
    assert main([*POPULATION, "--json"]) == 1
    error = _json(capsys)["error"]
    assert error["name"] == "ApiCertificateError"
    assert "(SSLCertVerificationError)" in error["message"]
    assert "Install Certificates.command" in error["message"]
    assert len(apis.requests) == 1
    assert main(["audit", "show", "--limit", "1"]) == 0
    assert "ApiCertificateError(SSLCertVerificationError), " in capsys.readouterr().out


def test_a_run_that_did_not_start_has_no_number(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["collect", "ecos_key_statistic", "--json"]) == 4
    output = capsys.readouterr()
    assert "run_id" not in json.loads(output.out)
    assert "run resume" not in output.err


def test_limits_are_shown_changed_and_reset(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["limit", "show"]) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert list(lines) == list(CONNECTIONS)
    assert "1초 1건, 1분 1,000건, 하루 20,000건" in lines["opendart"]
    assert "API마다 따로 셈" in lines["data.go.kr"]
    assert main(["limit", "set", "opendart", "--day", "40000", "--minute", "none"]) == 0
    assert "1초 1건, 하루 40,000건 (고침)" in capsys.readouterr().out
    assert main(["limit", "show", "--json"]) == 0
    found = {item["connection"]: item for item in _json(capsys)["limits"]}
    assert found["opendart"] == {
        "connection": "opendart",
        "second": 1,
        "minute": None,
        "hour": None,
        "day": 40_000,
        "per_api": False,
        "changed": ["day", "minute"],
    }
    assert main(["limit", "reset", "opendart", "--json"]) == 0
    assert _json(capsys)["day"] == 20_000
    assert main(["limit", "set", "opendart"]) == 2
    assert "--day" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-1", "x", "1.5", "9" * 11])
def test_a_wrong_limit_is_refused(value: str) -> None:
    with pytest.raises(SystemExit) as info:
        main(["limit", "set", "opendart", f"--day={value}"])
    assert info.value.code == 2


def test_a_request_sent_again_is_shown_with_its_number(
    apis: FakeApis, capsys: pytest.CaptureFixture[str]
) -> None:
    ConnectionStore().enable("worldbank")
    apis.status = 503
    assert main(POPULATION) == 1
    assert main(["audit", "show"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if "요청 보냄" in line]
    assert ["번째 시도" in line for line in lines] == [False, True, True, True]
    assert "4번째 시도" in lines[-1]


def test_an_unexpected_error_is_reported(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    KeyStore().save("ecos", KEY)

    def fail(_store: DataStore, _limit: int) -> None:
        raise RuntimeError(f"고장 {KEY}")

    monkeypatch.setattr(DataStore, "runs", fail)
    assert main(["run", "show", "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["error"]["name"] == "RuntimeError"
    assert "고장 ****" in output.err
    assert KEY not in output.out + output.err


def test_received_control_characters_do_not_reach_the_terminal(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = CATALOG["worldbank_country"].dataset
    store = DataStore()
    store.start_run(dataset, "run_1", {}, 1)
    rows = [{"id": "KOR", "name": "a\x1b[2Jb\r\nc\x9bd"}]
    store.load_piece(dataset, "run_1", 1, {}, rows, collected_at=datetime.now(timezone.utc))
    assert main(["data", "show", "worldbank_country"]) == 0
    assert capsys.readouterr().out == "[1]\n  id: KOR\n  name: a [2Jb c d\n"


@pytest.mark.parametrize("encoding", ["ascii", "cp949", "utf-8"])
def test_output_that_the_terminal_cannot_show(
    encoding: str, apis: FakeApis, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = CATALOG["worldbank_country"].dataset
    store = DataStore()
    store.start_run(dataset, "run_1", {}, 1)
    rows = [{"id": "KOR", "name": "가 é 😀"}]
    store.load_piece(dataset, "run_1", 1, {}, rows, collected_at=datetime.now(timezone.utc))
    for extra in ([], ["--json"]):
        raw = io.BytesIO()
        monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding=encoding))
        assert main(["data", "show", "worldbank_country", *extra]) == 0
        text = raw.getvalue().decode(encoding)
        if extra:
            assert json.loads(text)["rows"] == [{"id": "KOR", "name": "가 é 😀"}]
        else:
            assert "KOR" in text


@pytest.mark.parametrize(
    ("args", "with_errors"),
    [
        (["dataset", "list"], False),
        (["dataset", "list", "--json"], False),
        (["run", "--help"], False),
        (["dataset", "list"], True),
        (["data", "show", "worldbank_data"], True),
        (["dataset", "unknown"], True),
    ],
    ids=str,
)
def test_output_closed_early_ends_quietly(args: list[str], with_errors: bool) -> None:
    """읽던 쪽이 끝난 뒤에 쓴다. `with_errors`면 표준 오류도 같은 곳으로 보낸다."""
    code = f"import sys; from automaticrest.cli import main; input(); sys.exit(main({args!r}))"
    with subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if with_errors else subprocess.PIPE,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": ""},
    ) as program:
        assert program.stdin is not None
        assert program.stdout is not None
        program.stdout.close()
        program.stdin.write(b"\n")
        program.stdin.close()
        errors = b"" if program.stderr is None else program.stderr.read()
        assert (program.wait(60), errors) == (141, b"")


class _ClosedPipe(io.StringIO):
    """읽던 쪽이 닫은 출력."""

    def write(self, text: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")


def test_finished_pieces_stay_when_the_output_is_closed(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch
) -> None:
    ConnectionStore().enable("worldbank")
    with monkeypatch.context() as patch:
        patch.setattr("sys.stderr", _ClosedPipe())
        assert main([*POPULATION, "NY.GDP.MKTP.CD"]) == 141
    (record,) = DataStore().runs(10)
    assert (record.pieces_done, record.piece_count) == (1, 2)
    assert main(["run", "resume"]) == 0


def test_other_output_errors_are_still_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Full(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("sys.stdout", Full())
        assert main(["dataset", "list"]) == 1
    assert "No space left on device" in capsys.readouterr().err
