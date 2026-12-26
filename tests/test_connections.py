"""연결 목록, 켜고 끈 상태, 설정 폴더 테스트."""

from __future__ import annotations

from pathlib import Path

import pytest

from automaticrest import settings
from automaticrest.connections import CONNECTIONS, ConnectionStore


def test_connections_and_their_hosts() -> None:
    assert {name: connection.host for name, connection in CONNECTIONS.items()} == {
        "data.go.kr": "apis.data.go.kr",
        "db": "localhost:8710",
        "ecos": "ecos.bok.or.kr",
        "edinet": "api.edinet-fsa.go.jp",
        "edinet_dl": "disclosure2dl.edinet-fsa.go.jp",
        "finlife": "finlife.fss.or.kr",
        "fred": "api.stlouisfed.org",
        "kosis": "kosis.kr",
        "krx": "data-dbg.krx.co.kr",
        "law": "www.law.go.kr",
        "opendart": "opendart.fss.or.kr",
        "openfiscal": "openapi.openfiscaldata.go.kr",
        "sec": "data.sec.gov",
        "sec_www": "www.sec.gov",
        "twse": "openapi.twse.com.tw",
        "worldbank": "api.worldbank.org",
    }


def test_every_connection_is_off_at_first(fresh_home: Path) -> None:
    store = ConnectionStore()
    assert [name for name in CONNECTIONS if store.is_enabled(name)] == []
    assert not fresh_home.exists()


def test_an_api_key_does_not_turn_a_connection_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOMATICREST_ECOS_API_KEY", "test-key-1234567890")
    assert not ConnectionStore().is_enabled("ecos")


def test_the_state_is_kept_for_the_next_run() -> None:
    ConnectionStore().enable("worldbank")
    store = ConnectionStore()
    assert [name for name in CONNECTIONS if store.is_enabled(name)] == ["worldbank"]


def test_enable_and_disable_can_be_repeated() -> None:
    store = ConnectionStore()
    store.disable("worldbank")
    store.enable("worldbank")
    store.enable("worldbank")
    assert store.is_enabled("worldbank")
    store.disable("worldbank")
    store.disable("worldbank")
    assert not store.is_enabled("worldbank")


def test_an_unreadable_state_counts_as_off(monkeypatch: pytest.MonkeyPatch) -> None:
    store = ConnectionStore()
    store.enable("worldbank")

    def fail(_path: Path) -> bool:
        raise PermissionError("읽을 수 없음")

    monkeypatch.setattr(Path, "is_file", fail)
    assert not store.is_enabled("worldbank")


@pytest.mark.parametrize("name", ["", "example", "../worldbank", "WORLDBANK"])
def test_unknown_names_are_rejected(name: str, fresh_home: Path) -> None:
    store = ConnectionStore()
    for action in (store.is_enabled, store.enable, store.disable):
        with pytest.raises(ValueError):
            action(name)
    assert not fresh_home.exists()


@pytest.mark.parametrize(
    ("platform", "parts"),
    [
        ("win32", ("local", "automaticrest")),
        ("darwin", ("user", "Library", "Application Support", "automaticrest")),
        ("linux", ("user", ".local", "share", "automaticrest")),
    ],
)
def test_the_default_home_folder(
    platform: str, parts: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(settings.HOME_ENV_VAR)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")
    monkeypatch.setattr("sys.platform", platform)
    assert settings.home_dir() == tmp_path.joinpath(*parts)


def test_the_home_folder_can_be_changed(fresh_home: Path) -> None:
    assert settings.home_dir() == fresh_home
    assert settings.config_dir() == fresh_home / "config"
