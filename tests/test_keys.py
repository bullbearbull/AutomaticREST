"""API 키 보관 테스트 — 넣기, 찾는 차례, 지우기, 파일 권한, 기록을 남기지 못할 때."""

from __future__ import annotations

import json
import sys
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from automaticrest import keys
from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import MissingApiKeyError
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.files import lock_file
from automaticrest.keys import KeyDetails, KeyStore, KeyStoreError

KEY = "abcdefghij0123456789abcdefghij01"
OTHER = "zyxwvutsrq9876543210zyxwvutsrq98"
CONTACT = "someone@example.com"
WITH_KEY = [name for name, found in CONNECTIONS.items() if found.key_env is not None]


@pytest.fixture(autouse=True)
def no_environment_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)


def _audited() -> list[tuple[str, str, str]]:
    bodies = [json.loads(record.body) for record in AuditLog().read(100)]
    return [(body["action"], body["result"], body["connection"]) for body in bodies]


def test_only_these_connections_need_no_key() -> None:
    assert set(CONNECTIONS) - set(WITH_KEY) == {"edinet_dl", "twse", "worldbank"}
    assert all(CONNECTIONS[name].client is not None for name in WITH_KEY)


@pytest.mark.parametrize("name", WITH_KEY)
def test_a_saved_key_is_found_by_the_next_run(name: str, fresh_home: Path) -> None:
    key = CONTACT if CONNECTIONS[name].key_label == "연락처" else KEY
    assert KeyStore().find(name) is None
    KeyStore().save(name, f"  {key}\n")
    found = KeyStore().find(name)
    assert found is not None
    assert (found.key.secret, found.source) == (key, "file")
    assert KeyStore().require(name) == key
    assert [path.name for path in (fresh_home / "config" / "keys").iterdir()] == [
        "sec.key" if name == "sec_www" else f"{name}.key"
    ]


def test_saving_again_replaces_the_key() -> None:
    KeyStore().save("ecos", KEY)
    KeyStore().save("ecos", OTHER)
    assert KeyStore().require("ecos") == OTHER


def test_the_environment_comes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setenv("AUTOMATICREST_ECOS_API_KEY", f" {OTHER} ")
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.source) == (OTHER, "environment")
    monkeypatch.setenv("AUTOMATICREST_ECOS_API_KEY", " ")
    assert KeyStore().require("ecos") == KEY


@pytest.mark.skipif(sys.platform == "win32", reason="Windows의 권한은 폴더를 따른다")
def test_the_key_is_only_for_my_account(fresh_home: Path) -> None:
    folder = fresh_home / "config" / "keys"
    folder.mkdir(parents=True, mode=0o755)
    KeyStore().save("ecos", KEY)
    KeyStore().save("ecos", OTHER)
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "ecos.key").stat().st_mode & 0o777 == 0o600


def test_a_missing_key_tells_how_to_add_it() -> None:
    with pytest.raises(MissingApiKeyError) as info:
        KeyStore().require("kosis")
    assert "automaticrest key set kosis" in str(info.value)
    assert "AUTOMATICREST_KOSIS_API_KEY" in str(info.value)
    with pytest.raises(MissingApiKeyError, match="연락처가 없습니다") as info:
        KeyStore().require("sec")
    assert "AUTOMATICREST_SEC_CONTACT" in str(info.value)


def test_the_world_bank_needs_no_key(fresh_home: Path) -> None:
    assert KeyStore().require("worldbank") == ""
    with pytest.raises(ValueError, match="필요 없습니다"):
        KeyStore().save("worldbank", KEY)
    assert not fresh_home.exists()


@pytest.mark.parametrize("value", ["", " ", "가나다", "abc def", "abc\ndef", "a" * 1001])
def test_a_wrong_key_does_not_replace_the_saved_one(value: str) -> None:
    KeyStore().save("ecos", KEY)
    with pytest.raises(ValueError):
        KeyStore().save("ecos", value)
    assert KeyStore().require("ecos") == KEY


def test_the_preset_checks_the_shape_of_the_key() -> None:
    with pytest.raises(ValueError, match="32"):
        KeyStore().save("fred", "short-key")
    with pytest.raises(ValueError, match="이메일이어야") as info:
        KeyStore().save("sec", KEY)
    assert KEY not in str(info.value)


def test_setting_and_removing_are_recorded() -> None:
    KeyStore().save("ecos", KEY)
    assert KeyStore().remove("ecos")
    assert not KeyStore().remove("ecos")
    assert KeyStore().find("ecos") is None
    assert _audited() == [
        ("key.set", "changing", "ecos"),
        ("key.set", "changed", "ecos"),
        ("key.remove", "changed", "ecos"),
    ]


def test_connections_that_share_a_key_change_the_same_one() -> None:
    KeyStore().save("sec_www", CONTACT)
    assert KeyStore().require("sec") == KeyStore().require("sec_www") == CONTACT
    assert KeyStore().remove("sec_www")
    assert KeyStore().find("sec") is None
    with pytest.raises(MissingApiKeyError, match="automaticrest key set sec 명령"):
        KeyStore().require("sec_www")
    assert {connection for _action, _result, connection in _audited()} == {"sec"}


def test_a_key_does_not_turn_the_connection_on() -> None:
    KeyStore().save("ecos", KEY)
    assert not ConnectionStore().is_enabled("ecos")


@pytest.mark.parametrize("failing", ["changing", "changed"])
@pytest.mark.parametrize("previous", [None, KEY])
def test_a_change_that_cannot_be_recorded_is_undone(
    failing: str, previous: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if previous is not None:
        KeyStore().save("ecos", previous)
    record = AuditLog.key_change

    def fail(log: AuditLog, action: object, result: str, connection: str) -> None:
        if result == failing:
            raise AuditLogError("쓸 수 없음")
        record(log, action, result, connection)  # type: ignore[arg-type]

    monkeypatch.setattr(AuditLog, "key_change", fail)
    with pytest.raises(AuditLogError):
        KeyStore().save("ecos", OTHER)
    found = KeyStore().find("ecos")
    assert (None if found is None else found.key.secret) == previous


def test_a_key_that_cannot_be_written_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_path: Path, _text: str) -> None:
        raise PermissionError(f"쓸 수 없음 {OTHER}")

    KeyStore().save("ecos", KEY)
    monkeypatch.setattr(keys, "write_private", fail)
    with pytest.raises(KeyStoreError, match="PermissionError") as info:
        KeyStore().save("ecos", OTHER)
    assert OTHER not in str(info.value)
    assert KeyStore().require("ecos") == KEY
    assert _audited()[-1] == ("key.set", "failed", "ecos")


def test_a_broken_key_file_can_be_removed(fresh_home: Path) -> None:
    path = fresh_home / "config" / "keys" / "ecos.key"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\x00")
    with pytest.raises(KeyStoreError, match="automaticrest key remove ecos"):
        KeyStore().find("ecos")
    assert KeyStore().remove("ecos")
    KeyStore().save("ecos", KEY)
    assert KeyStore().require("ecos") == KEY


def test_only_the_keys_this_program_used_are_known(monkeypatch: pytest.MonkeyPatch) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setattr(keys, "_SEEN", {})
    monkeypatch.setenv("AUTOMATICREST_KOSIS_API_KEY", OTHER)
    assert keys.known_values() == [OTHER]
    KeyStore().require("ecos")
    assert keys.known_values() == [OTHER, KEY]


def test_dates_and_a_memo_are_kept_next_to_the_key(fresh_home: Path) -> None:
    details = KeyDetails(date(2026, 12, 1), date(2028, 12, 1), "회사 계정")
    KeyStore().save("ecos", KEY, details)
    found = KeyStore().find("ecos")
    assert found is not None
    assert found.details == details
    changed = replace(details, expires_on=date(2030, 12, 1))
    KeyStore().describe("ecos", changed)
    assert KeyStore().find("ecos") == replace(found, details=changed)
    KeyStore().save("ecos", OTHER)
    found = KeyStore().find("ecos")
    assert found is not None
    assert found.details == KeyDetails()
    KeyStore().describe("ecos", details)
    assert KeyStore().remove("ecos")
    assert list((fresh_home / "config" / "keys").iterdir()) == []


@pytest.mark.parametrize("text", ["", "[]", '{"expires_on": "언젠가"}', '{"memo": "가\\n나"}'])
def test_a_key_works_without_readable_dates(text: str, fresh_home: Path) -> None:
    KeyStore().save("ecos", KEY, KeyDetails(memo="메모"))
    (fresh_home / "config" / "keys" / "ecos.json").write_text(text, encoding="utf-8")
    found = KeyStore().find("ecos")
    assert found is not None
    assert (found.key.secret, found.details) == (KEY, KeyDetails())


def test_wrong_details_are_refused() -> None:
    with pytest.raises(ValueError, match="빠릅니다"):
        KeyDetails(date(2026, 12, 2), date(2026, 12, 1))
    for memo in ("가" * 201, "가\n나"):
        with pytest.raises(ValueError, match="메모"):
            KeyDetails(memo=memo)
    with pytest.raises(ValueError, match="키를 적지") as info:
        KeyStore().save("ecos", KEY, KeyDetails(memo=f"키는 {KEY}"))
    assert KEY not in str(info.value)
    with pytest.raises(ValueError, match="보관하고 있지 않습니다"):
        KeyStore().describe("ecos", KeyDetails(memo="메모"))
    assert KeyStore().find("ecos") is None


def test_days_left_counts_from_today() -> None:
    assert KeyDetails().days_left is None
    assert KeyDetails(expires_on=date.today() + timedelta(days=30)).days_left == 30
    assert KeyDetails(expires_on=date.today() - timedelta(days=1)).days_left == -1


def test_two_programs_do_not_change_keys_together(
    fresh_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setattr(keys, "_LOCK_TIMEOUT", 0.0)
    lock = lock_file(fresh_home / "config" / "keys.lock", 0.0)
    assert lock is not None
    with closing(lock):
        with pytest.raises(KeyStoreError, match="다른 곳에서"):
            KeyStore().save("ecos", OTHER)
        assert KeyStore().require("ecos") == KEY
    KeyStore().save("ecos", OTHER)
    assert KeyStore().require("ecos") == OTHER
