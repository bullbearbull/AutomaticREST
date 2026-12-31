"""맥의 키체인에 키를 두는 테스트.

앞쪽은 메모리에만 있는 가짜 키체인으로 어디서나 돌고, 뒤쪽은 `AUTOMATICREST_TEST_KEYCHAIN=1`을 준
맥에서만 진짜 키체인을 쓴다. 진짜 키체인에는 시험마다 새로 지은 이름으로 넣고 끝나면 지운다.
"""

from __future__ import annotations

import json
import os
import plistlib
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest

from automaticrest import keychain as keychain_module
from automaticrest import keys
from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import MissingApiKeyError
from automaticrest.connections import CONNECTIONS
from automaticrest.keychain import Keychain, KeychainError, open_keychain
from automaticrest.keys import KeyDetails, KeyLockedError, KeyStore, KeyStoreError, Moved
from tests.conftest import FakeKeychain, FakeVault

KEY = "abcdefghij0123456789abcdefghij01"
OTHER = "zyxwvutsrq9876543210zyxwvutsrq98"
DETAILS = KeyDetails(date(2026, 12, 1), date(2028, 12, 1), "회사 계정")


@pytest.fixture(autouse=True)
def no_environment_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)


@pytest.fixture
def old_files(monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain) -> Callable[..., None]:
    """키체인을 쓰기 전처럼 키를 파일에 넣는 함수."""

    def save(name: str, value: str, details: KeyDetails | None = None) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(keys, "open_keychain", lambda _account: None)
            KeyStore().save(name, value, details)

    return save


def _files_with(folder: Path, value: str) -> list[str]:
    return [
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file() and value.encode() in path.read_bytes()
    ]


def _audited() -> list[tuple[str, str, str]]:
    bodies = [json.loads(record.body) for record in AuditLog().read(100)]
    return [(body["action"], body["result"], body.get("connection", "")) for body in bodies]


def test_a_key_is_kept_only_in_the_keychain(keychain: FakeKeychain, fresh_home: Path) -> None:
    KeyStore().save("ecos", KEY, DETAILS)
    KeyStore().save("kosis", OTHER)
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.source, found.details) == (KEY, "keychain", DETAILS)
    assert KeyStore().require("kosis") == OTHER
    assert len(keychain.items) == 1
    for value in (KEY, OTHER, "회사 계정", "2028-12-01"):
        assert _files_with(fresh_home, value) == []


def test_each_settings_folder_has_its_own_item(
    keychain: FakeKeychain, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setenv("AUTOMATICREST_HOME", str(tmp_path / "other"))
    assert KeyStore().find("ecos") is None
    KeyStore().save("ecos", OTHER)
    assert len(keychain.items) == 2


def test_changing_and_removing_one_key_keeps_the_others(keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY, DETAILS)
    KeyStore().save("kosis", KEY)
    KeyStore().save("kosis", OTHER)
    KeyStore().describe("kosis", DETAILS)
    found = KeyStore().find("kosis")
    assert found is not None
    assert (found.key.secret, found.details) == (OTHER, DETAILS)
    assert KeyStore().remove("kosis")
    assert not KeyStore().remove("kosis")
    assert KeyStore().find("kosis") is None
    assert KeyStore().require("ecos") == KEY
    assert KeyStore().remove("ecos")
    assert keychain.items == {}


def test_keys_of_a_newer_version_are_not_lost(keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    [(account, data)] = keychain.items.items()
    bundle = json.loads(data)
    bundle["keys"]["someday"] = {"key": OTHER, "more": [1]}
    keychain.items[account] = json.dumps(bundle).encode()
    KeyStore().save("kosis", OTHER)
    assert KeyStore().remove("ecos")
    assert json.loads(keychain.items[account])["keys"]["someday"] == {"key": OTHER, "more": [1]}


@pytest.mark.parametrize("data", [b"", b"\xff", b"[]", b'{"version": 2, "keys": {}}', b"{}"])
def test_an_unknown_item_is_never_written_over(data: bytes, keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    [account] = keychain.items
    keychain.items[account] = data
    for change in (
        lambda: KeyStore().save("kosis", OTHER),
        lambda: KeyStore().remove("ecos"),
        lambda: KeyStore().describe("ecos", DETAILS),
        lambda: KeyStore().find("ecos"),
    ):
        with pytest.raises(KeyStoreError, match="바꾸지 않았습니다"):
            change()
    assert keychain.items == {account: data}


def test_a_locked_item_is_never_written_over(keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    before = dict(keychain.items)
    keychain.locked = True
    for change in (
        lambda: KeyStore().save("kosis", OTHER),
        lambda: KeyStore().save("ecos", OTHER),
        lambda: KeyStore().remove("ecos"),
        lambda: KeyStore().describe("ecos", DETAILS),
        lambda: KeyStore().require("kosis"),
    ):
        with pytest.raises(KeyLockedError, match="automaticrest key allow"):
            change()
    assert keychain.items == before
    assert keychain.windows == 0
    keychain.locked = False
    assert KeyStore().require("ecos") == KEY


def test_allowing_asks_once(keychain: FakeKeychain) -> None:
    assert not KeyStore().allow()
    KeyStore().save("ecos", KEY)
    KeyStore().save("kosis", OTHER)
    assert KeyStore().allow()
    assert keychain.windows == 0
    keychain.locked = True
    assert KeyStore().allow()
    assert keychain.windows == 1
    assert KeyStore().require("ecos") == KEY
    assert KeyStore().require("kosis") == OTHER


@pytest.mark.parametrize("answer", ["허용", "거부"])
def test_allowing_only_once_is_not_enough(answer: str, keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    keychain.locked, keychain.answer = True, answer
    with pytest.raises(KeyLockedError, match="항상 허용"):
        KeyStore().allow()


def test_files_are_used_until_they_are_moved(
    keychain: FakeKeychain, old_files: Callable[..., None], fresh_home: Path
) -> None:
    old_files("ecos", KEY, DETAILS)
    old_files("sec", "someone@example.com")
    KeyStore().save("kosis", OTHER)
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.source, found.details) == (KEY, "file", DETAILS)
    assert KeyStore().files() == ["ecos", "sec"]
    # 키체인을 읽지 못해도 아직 옮기지 않은 키로는 모을 수 있다.
    keychain.locked = True
    assert KeyStore().require("ecos") == KEY
    keychain.locked = False

    assert KeyStore().move_files() == Moved(["ecos", "sec"], [])
    assert KeyStore().move_files() == Moved([], [])
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.source, found.details) == (KEY, "keychain", DETAILS)
    assert KeyStore().require("sec_www") == "someone@example.com"
    assert list((fresh_home / "config" / "keys").iterdir()) == []
    assert _files_with(fresh_home, KEY) == []
    recorded = _audited()
    assert ("key.move", "changing", "ecos") in recorded
    assert ("key.move", "changed", "ecos") in recorded


def test_dates_of_a_file_can_be_changed_before_it_is_moved(
    keychain: FakeKeychain, old_files: Callable[..., None]
) -> None:
    old_files("ecos", KEY)
    KeyStore().describe("ecos", DETAILS)
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.source, found.details) == ("file", DETAILS)
    assert keychain.items == {}


def test_a_new_key_replaces_the_old_file(
    keychain: FakeKeychain, old_files: Callable[..., None], fresh_home: Path
) -> None:
    old_files("ecos", KEY, DETAILS)
    KeyStore().save("ecos", OTHER)
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.source, found.details) == (OTHER, "keychain", KeyDetails())
    assert _files_with(fresh_home, KEY) == []


def test_removing_a_key_removes_the_file_too(
    keychain: FakeKeychain, old_files: Callable[..., None]
) -> None:
    KeyStore().save("ecos", KEY)
    old_files("ecos", OTHER)
    assert KeyStore().remove("ecos")
    assert KeyStore().find("ecos") is None


def test_a_different_key_in_a_file_is_left_alone(
    keychain: FakeKeychain, old_files: Callable[..., None]
) -> None:
    KeyStore().save("ecos", KEY)
    KeyStore().save("kosis", KEY)
    old_files("ecos", OTHER)
    old_files("kosis", KEY)
    assert KeyStore().move_files() == Moved(["kosis"], ["ecos"])
    assert KeyStore().files() == ["ecos"]
    assert KeyStore().require("ecos") == KEY


def _fail_to_write(_vault: FakeVault, _data: bytes) -> None:
    raise KeychainError("-61")


def _write_something_else(vault: FakeVault, data: bytes) -> None:
    vault._keychain.items[vault._account] = data[:-1]


@pytest.mark.parametrize("write", [_fail_to_write, _write_something_else])
@pytest.mark.parametrize("has_other", [False, True])
def test_a_failed_move_keeps_the_file_and_the_other_keys(
    write: Callable[[FakeVault, bytes], None],
    has_other: bool,
    keychain: FakeKeychain,
    old_files: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if has_other:
        KeyStore().save("kosis", OTHER)
    before = dict(keychain.items)
    old_files("ecos", KEY)
    works = FakeVault.write
    writes = iter([write])
    monkeypatch.setattr(FakeVault, "write", lambda vault, data: next(writes, works)(vault, data))
    with pytest.raises(KeyStoreError):
        KeyStore().move_files()
    assert keychain.items == before
    assert KeyStore().files() == ["ecos"]
    assert KeyStore().require("ecos") == KEY
    assert _audited()[-1] == ("key.move", "failed", "ecos")


def test_a_move_that_cannot_be_recorded_is_undone(
    keychain: FakeKeychain, old_files: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    old_files("ecos", KEY)
    record = AuditLog.key_change

    def fail(log: AuditLog, action: object, result: str, connection: str) -> None:
        if result == "changed":
            raise AuditLogError("쓸 수 없음")
        record(log, action, result, connection)  # type: ignore[arg-type]

    monkeypatch.setattr(AuditLog, "key_change", fail)
    with pytest.raises(AuditLogError):
        KeyStore().move_files()
    assert keychain.items == {}
    assert KeyStore().require("ecos") == KEY


def test_other_computers_keep_using_files() -> None:
    assert not KeyStore().encrypted
    assert not KeyStore().allow()
    with pytest.raises(ValueError, match="맥에만"):
        KeyStore().move_files()
    KeyStore().save("ecos", KEY)
    assert KeyStore().files() == ["ecos"]
    if sys.platform != "darwin":
        assert open_keychain("시험") is None


# 진짜 키체인

real_keychain = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("AUTOMATICREST_TEST_KEYCHAIN") != "1",
    reason="맥에서 AUTOMATICREST_TEST_KEYCHAIN=1을 줄 때만 진짜 키체인을 쓴다",
)
#: 설정 폴더의 키를 진짜 키체인에서 찾아 끝 네 글자를 적는 프로그램. 읽지 못하면 까닭을 적는다.
_READER = """
import sys
from automaticrest.keys import KeyStore, KeyStoreError
try:
    found = KeyStore().find("ecos")
    print(found.source, found.key.masked())
except KeyStoreError as exc:
    print(type(exc).__name__, exc)
"""


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """시험마다 새로 지은 이름. 끝나면 그 이름의 항목을 지운다."""
    name = f"automaticrest-test-{secrets.token_hex(8)}"
    yield name
    Keychain(name).delete()


@pytest.fixture
def real_home(monkeypatch: pytest.MonkeyPatch, fresh_home: Path) -> Iterator[Path]:
    """진짜 키체인을 쓰는 새 설정 폴더. 항목의 이름은 이 폴더의 경로다."""
    monkeypatch.setattr(keys, "open_keychain", Keychain)
    yield fresh_home
    Keychain(str((fresh_home / "config" / "keys").resolve())).delete()


def _read_with(python: str | Path) -> str:
    """다른 프로그램으로 키를 읽는다. 창이 떠서 멈추면 시간 초과로 실패한다."""
    source = Path(keys.__file__).parents[1]
    code = f"import sys; sys.path.insert(0, {str(source)!r})\n{_READER}"
    done = subprocess.run(
        [str(python), "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    return done.stdout.strip()


def _signature(python: str | Path) -> str:
    """도는 파이썬을 맥이 같은 프로그램으로 알아보는 조건. 서명한 곳이나 파일의 해시다."""
    code = """
import os, subprocess
command = ["/usr/bin/codesign", "-d", "-r-", f"+{os.getpid()}"]
print(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
"""
    done = subprocess.run(
        [str(python), "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    _, found, condition = done.stdout.partition("designated => ")
    assert found, done.stdout
    return condition.strip()


@real_keychain
def test_the_real_keychain_keeps_changes_and_removes(account: str) -> None:
    vault = Keychain(account)
    assert vault.read() is None
    vault.delete()
    for data in (b"first", "둘째 값".encode(), b"x" * 20_000):
        vault.write(data)
        assert vault.read() == data
    assert Keychain(f"{account}-other").read() is None
    vault.delete()
    assert vault.read() is None


@real_keychain
def test_windows_are_allowed_again_after_each_use(account: str) -> None:
    import ctypes

    _cf, sec = keychain_module._frameworks()
    Keychain(account).write(b"value")
    Keychain(account).read()
    allowed = ctypes.c_ubyte(0)
    assert sec.SecKeychainGetUserInteractionAllowed(ctypes.byref(allowed)) == 0
    assert allowed.value == 1


@real_keychain
def test_the_next_run_reads_the_key_without_a_window(real_home: Path) -> None:
    KeyStore().save("ecos", KEY)
    KeyStore().save("ecos", OTHER, DETAILS)
    assert _read_with(sys.executable) == "keychain ****rq98"
    assert _files_with(real_home, OTHER) == []


@real_keychain
def test_another_python_never_opens_a_window(real_home: Path) -> None:
    """맥은 서명으로 프로그램을 가린다. 서명한 곳이 같은 파이썬은 묻지 않고 읽는다."""
    others = {
        found.resolve(): found
        for minor in range(10, 20)
        for folder in ("/opt/homebrew/bin", "/usr/local/bin")
        if (found := Path(folder, f"python3.{minor}")).exists()
    }
    others.pop(Path(sys.executable).resolve(), None)
    if not others:
        pytest.skip("다른 파이썬이 없습니다.")
    KeyStore().save("ecos", KEY)
    mine = _signature(sys.executable)
    for python in others.values():
        theirs, shown = _signature(python), _read_with(python)
        if theirs == mine:
            expected = "keychain ****ij01"
        else:
            expected = "KeyLockedError 맥이 키체인의 키를 읽지 못하게 했습니다"
        assert shown.startswith(expected), (str(python), mine, theirs)
    assert KeyStore().require("ecos") == KEY


@real_keychain
def test_a_scheduled_job_reads_the_key_without_a_window(real_home: Path, tmp_path: Path) -> None:
    KeyStore().save("ecos", KEY)
    label = f"automaticrest-test-{secrets.token_hex(8)}"
    output = tmp_path / "output.txt"
    job = tmp_path / f"{label}.plist"
    source = Path(keys.__file__).parents[1]
    job.write_bytes(
        plistlib.dumps(
            {
                "Label": label,
                "ProgramArguments": [sys.executable, "-c", _READER],
                "EnvironmentVariables": {
                    "AUTOMATICREST_HOME": str(real_home),
                    "PYTHONPATH": str(source),
                    "PYTHONIOENCODING": "utf-8",
                },
                "RunAtLoad": True,
                "StandardOutPath": str(output),
                "StandardErrorPath": str(output),
            }
        )
    )
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootstrap", domain, str(job)], check=True, timeout=60)
    try:
        for _ in range(300):
            if output.is_file() and output.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        assert output.read_text(encoding="utf-8").strip() == "keychain ****ij01"
    finally:
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], check=False, timeout=60)


@real_keychain
def test_moving_files_to_the_real_keychain(
    real_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(keys, "open_keychain", lambda _account: None)
        KeyStore().save("ecos", KEY, DETAILS)
    assert _read_with(sys.executable) == "file ****ij01"
    assert KeyStore().move_files() == Moved(["ecos"], [])
    assert _read_with(sys.executable) == "keychain ****ij01"
    assert KeyStore().remove("ecos")
    with pytest.raises(MissingApiKeyError):
        KeyStore().require("ecos")
