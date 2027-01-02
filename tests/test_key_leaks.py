"""API 키가 어디에도 새지 않는지 보는 테스트.

명령으로 키를 넣고, 연결을 켜고, 모든 데이터셋을 모은다. 서버가 키를 되돌려주는 정상 응답과
오류 응답, 연결 오류를 섞은 뒤, 키를 담는 파일 하나를 뺀 모든 파일과 모든 출력에서 키의
조각을 찾는다. 네트워크와 실제 키는 쓰지 않는다.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import socket
import ssl
import sys
import traceback
import urllib.error
import urllib.parse
from collections.abc import Callable
from pathlib import Path

import pytest

from automaticrest import outbound
from automaticrest.catalog import CATALOG
from automaticrest.cli import main
from automaticrest.collect.client import CollectError, RateLimiter
from automaticrest.connections import CONNECTIONS, ConnectionStore, get_key_connection
from automaticrest.key_setup import CHECKS, KeyCheck, add_key, check_key, list_connections
from automaticrest.keys import KeyExistsError, KeyStore
from automaticrest.runner import collect
from tests.conftest import FakeTime
from tests.fake_apis import FakeApis

#: 가짜 키 — 영문 소문자와 숫자 32자(FRED와 KRX가 받는 모양). 어디를 다섯 글자 잘라도 16진수에
#: 없는 글자가 들어 있어, 해시나 번호와 우연히 겹치지 않는다.
PLAIN_KEY = "zq7xk2wv9mj4ht6rp3ny8gs5lu0ozqxw"
#: 주소에 실을 때 인코딩되는 기호가 든 키.
SYMBOL_KEY = "zq7xk2wv9mj4ht+6rp3ny8/gs5lu0ozqxw=="
#: `OC`처럼 짧은 값.
SHORT_KEY = "zqxwvkj"
#: 키 대신 받는 이메일.
CONTACT = "zq7xk2wv9mj4ht@6rp3ny8gs5lu0.ozqxw"
KEYS = {name: SYMBOL_KEY for name, found in CONNECTIONS.items() if found.key_env is not None}
KEYS |= {"fred": PLAIN_KEY, "krx": PLAIN_KEY, "law": SHORT_KEY}
KEYS |= {"sec": CONTACT, "sec_www": CONTACT}
#: 키는 넣을 수 있지만 모을 데이터셋이 없는 연결.
WITHOUT_DATASETS = {"db"}
#: 키를 써서 데이터를 모으는 연결.
COLLECTED = [name for name in KEYS if name not in WITHOUT_DATASETS]
PIECE = 5

#: 연결하지 못하는 여러 모양. 오류의 글에는 주소와 키가 들어 있다.
CONNECTION_ERRORS: dict[str, Callable[[str], BaseException]] = {
    "url-error": urllib.error.URLError,
    "timeout": TimeoutError,
    "certificate": lambda note: urllib.error.URLError(ssl.SSLCertVerificationError(1, note)),
    "unknown-host": lambda note: urllib.error.URLError(socket.gaierror(-2, note)),
    "bad-status-line": http.client.BadStatusLine,
    "invalid-url": http.client.InvalidURL,
    "incomplete-read": lambda note: http.client.IncompleteRead(note.encode(), 10),
    "interrupt": KeyboardInterrupt,
}
STATUSES = {"http-error": 500, "unavailable": 503, "over-limit": 429}
ENDINGS = ["rows", "api-error", *STATUSES, *CONNECTION_ERRORS]


class _Terminal(io.StringIO):
    """터미널로 보이는 표준 입력."""

    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """소켓을 쓰면 실패하게 하고, 환경 변수의 키를 지우고, 다시 보내는 수를 줄인다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    # 다시 보내는 길은 지나되 한 번만 다시 보낸다.
    monkeypatch.setattr(outbound, "RETRY_DELAYS", (1.0,))
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)


@pytest.fixture
def apis(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """모든 서비스의 대역을 출구에 끼운다."""
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    return fake


def _hidden(key: str) -> set[bytes]:
    """남아 있으면 안 되는 것 — 키의 다섯 글자 조각 모두, 끝 4자리, base64, 해시."""
    found = {key[start : start + PIECE].encode() for start in range(len(key) - PIECE + 1)}
    digest = hashlib.sha256(key.encode())
    encoded = base64.b64encode(key.encode()).rstrip(b"=")[:-1]
    return {*found, key[-4:].encode(), encoded, digest.hexdigest().encode(), digest.digest()}


def _assert_hidden(content: bytes, key: str, where: str) -> None:
    for text in _hidden(key):
        assert text not in content, f"{where}에 키의 조각이 있습니다."
        assert text not in content.lower(), f"{where}에 키의 조각이 있습니다."


def _assert_files_hide(folder: Path, key: str, name: str) -> None:
    """키를 담는 파일 하나를 뺀 모든 파일의 이름과 내용을 본다."""
    files = [path for path in folder.rglob("*") if path.is_file()]
    key_file = folder / "automaticrest-home" / "config" / "keys"
    key_file /= f"{get_key_connection(name).name}.key"
    assert files
    for path in files:
        relative = path.relative_to(folder).as_posix()
        _assert_hidden(relative.encode(), key, f"파일 이름 {relative}")
        if path != key_file:
            _assert_hidden(path.read_bytes(), key, relative)


def _set_key(monkeypatch: pytest.MonkeyPatch, name: str, key: str) -> int:
    """터미널에서 키를 입력한 것처럼 한다."""
    monkeypatch.setattr("sys.stdin", _Terminal())
    monkeypatch.setattr("getpass.getpass", lambda *_args, **_kwargs: key)
    return main(["key", "set", name])


def _collect_args(dataset: str) -> list[str]:
    """조건을 데이터셋이 알려 주는 예로 채운 명령."""
    args = ["collect", dataset]
    for condition in CATALOG[dataset].example:
        example = condition.example
        values = example if isinstance(example, tuple) else (example,)
        args += [condition.option, *map(str, values)]
    return args


def _end(apis: FakeApis, ending: str) -> None:
    """대역이 요청을 끝내는 방법을 정한다."""
    apis.failing = ending != "rows"
    apis.status = STATUSES.get(ending, 200)
    apis.error = CONNECTION_ERRORS.get(ending)


def _datasets(connection: str) -> list[str]:
    return [name for name, found in CATALOG.items() if found.dataset.connection == connection]


def test_every_other_connection_has_a_dataset() -> None:
    collected = {found.dataset.connection for found in CATALOG.values()}
    assert collected == set(CONNECTIONS) - WITHOUT_DATASETS


def test_the_search_finds_a_piece_of_the_key() -> None:
    for text in (PLAIN_KEY, PLAIN_KEY[10:15], PLAIN_KEY[-4:], PLAIN_KEY.upper()):
        with pytest.raises(AssertionError):
            _assert_hidden(f"앞 {text} 뒤".encode(), PLAIN_KEY, "글")
    _assert_hidden(b"****", PLAIN_KEY, "글")


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("name", list(KEYS))
def test_only_the_key_commands_show_the_last_four(
    name: str,
    as_json: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = KEYS[name]
    shown = "****" if name in ("law", "sec", "sec_www") else f"****{key[-4:]}"
    monkeypatch.setattr("sys.stdin", _Terminal())
    monkeypatch.setattr("getpass.getpass", lambda *_args, **_kwargs: key)
    for action in ("set", "set", "status", "remove"):
        assert main(["key", action, name, *(["--json"] if as_json else [])]) == 0
        output = capsys.readouterr()
        assert (shown in output.out) == (action != "remove")
        assert shown not in output.err
        _assert_hidden((output.out + output.err).replace(shown, "").encode(), key, action)
        _assert_files_hide(tmp_path, key, name)
    assert not list((tmp_path / "automaticrest-home" / "config" / "keys").iterdir())


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("name", COLLECTED)
def test_nothing_keeps_the_key_after_collecting(
    name: str,
    ending: str,
    tmp_path: Path,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = KEYS[name]
    assert _set_key(monkeypatch, name, key) == 0
    for dataset in _datasets(name):
        for used in CATALOG[dataset].dataset.connections:
            ConnectionStore().enable(used)
    capsys.readouterr()
    _end(apis, ending)
    for dataset in _datasets(name):
        for extra in ([], ["--json"]):
            code = main([*_collect_args(dataset), *extra])
            assert (code == 0) == (ending == "rows"), capsys.readouterr().err
            output = capsys.readouterr()
            assert output.out + output.err
            _assert_hidden((output.out + output.err).encode(), key, f"{dataset}의 출력")
            if ending == "rows":
                assert "****" in _shown_and_exported(dataset, tmp_path, capsys, key)
    assert set(apis.keys) == {key}
    for args in (["audit", "show", "--limit", "500"], ["audit", "verify"], ["run", "show"]):
        for extra in ([], ["--json"]):
            assert main([*args, *extra]) == 0
            output = capsys.readouterr()
            _assert_hidden((output.out + output.err).encode(), key, args[0])
    _assert_files_hide(tmp_path, key, name)


@pytest.mark.parametrize("ending", ["rows", "api-error", "url-error"])
def test_an_encoded_portal_key_is_hidden_in_both_forms(
    ending: str,
    tmp_path: Path,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    encoded = urllib.parse.quote(SYMBOL_KEY, safe="")
    assert _set_key(monkeypatch, "data.go.kr", encoded) == 0
    ConnectionStore().enable("data.go.kr")
    capsys.readouterr()
    _end(apis, ending)
    for dataset in _datasets("data.go.kr"):
        main(_collect_args(dataset))
        output = capsys.readouterr()
        for key in (SYMBOL_KEY, encoded):
            _assert_hidden((output.out + output.err).encode(), key, f"{dataset}의 출력")
    assert set(apis.keys) == {SYMBOL_KEY}
    for key in (SYMBOL_KEY, encoded):
        _assert_files_hide(tmp_path, key, "data.go.kr")


def _shown_and_exported(
    dataset: str, folder: Path, capsys: pytest.CaptureFixture[str], key: str
) -> str:
    """저장한 데이터를 화면과 파일로 내보내 키를 찾고, 화면의 글을 돌려준다."""
    path = folder / "out" / f"{dataset}.csv"
    shown = ""
    for args in (["data", "show", dataset], ["data", "export", dataset, str(path), "--overwrite"]):
        for extra in ([], ["--json"]):
            assert main([*args, *extra]) == 0
            output = capsys.readouterr()
            _assert_hidden((output.out + output.err).encode(), key, " ".join(args[:2]))
            shown += output.out
    _assert_hidden(path.read_bytes(), key, path.name)
    return shown


@pytest.mark.parametrize("name", COLLECTED)
def test_a_blocked_request_does_not_show_the_key(
    name: str,
    tmp_path: Path,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _set_key(monkeypatch, name, KEYS[name]) == 0
    capsys.readouterr()
    assert main(_collect_args(_datasets(name)[0])) == 3
    output = capsys.readouterr()
    assert apis.requests == []
    _assert_hidden((output.out + output.err).encode(), KEYS[name], "출력")
    _assert_files_hide(tmp_path, KEYS[name], name)


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("saved", [False, True], ids=["new", "saved"])
@pytest.mark.parametrize(
    "args",
    [
        [PLAIN_KEY],
        ["key", PLAIN_KEY],
        ["key", "set", PLAIN_KEY],
        ["key", "set", "fred", PLAIN_KEY],
        ["key", "set", "fred", f"--key={PLAIN_KEY}"],
        ["key", "set", "fred", f"--json={PLAIN_KEY}"],
        ["key", "status", PLAIN_KEY],
        ["key", "remove", PLAIN_KEY],
        ["connection", "enable", PLAIN_KEY],
        ["dataset", "describe", PLAIN_KEY],
        ["data", "show", PLAIN_KEY],
        ["audit", "show", "--limit", PLAIN_KEY],
        ["collect", PLAIN_KEY],
        ["collect", "fred_observation", "--series-ids", "GDP", "--api-key", PLAIN_KEY],
        ["collect", "fred_observation", "--series-ids", "GDP", f"--api-key={PLAIN_KEY}"],
        ["collect", "fred_observation", "--series-ids", "GDP", "--units", PLAIN_KEY],
        ["collect", "fred_observation", "--series-ids", "GDP", "--start", PLAIN_KEY],
        ["collect", "fred_series", "--text", "gdp", "--max-rows", PLAIN_KEY],
    ],
    ids=lambda args: " ".join(args).replace(PLAIN_KEY, "KEY"),
)
def test_a_key_typed_as_an_argument_is_not_repeated(
    args: list[str],
    saved: bool,
    as_json: bool,
    tmp_path: Path,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if saved:
        assert _set_key(monkeypatch, "fred", PLAIN_KEY) == 0
    ConnectionStore().enable("fred")
    capsys.readouterr()
    with pytest.raises(SystemExit) as info:
        raise SystemExit(main([*args, *(["--json"] if as_json else [])]))
    assert info.value.code in (2, 4)
    output = capsys.readouterr()
    assert output.out + output.err
    _assert_hidden((output.out + output.err).encode(), PLAIN_KEY, "출력")
    _assert_files_hide(tmp_path, PLAIN_KEY, "fred")
    assert apis.requests == []


@pytest.mark.parametrize("dataset", ["fred_observation", "fred_series"])
def test_a_key_typed_as_a_condition_is_refused_before_it_is_kept(
    dataset: str,
    tmp_path: Path,
    apis: FakeApis,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _set_key(monkeypatch, "fred", PLAIN_KEY) == 0
    ConnectionStore().enable("fred")
    capsys.readouterr()
    option = CATALOG[dataset].conditions[0].option
    assert main(["collect", dataset, option, f"가 {PLAIN_KEY}"]) == 2
    output = capsys.readouterr()
    assert "API 키" in output.err
    _assert_hidden((output.out + output.err).encode(), PLAIN_KEY, "출력")
    _assert_files_hide(tmp_path, PLAIN_KEY, "fred")
    assert apis.requests == []


@pytest.mark.parametrize("ending", ["api-error", "url-error"])
@pytest.mark.parametrize("name", COLLECTED)
def test_an_error_in_python_does_not_show_the_key(name: str, ending: str, apis: FakeApis) -> None:
    KeyStore().save(name, KEYS[name])
    ConnectionStore().enable(name)
    _end(apis, ending)
    found = CATALOG[_datasets(name)[0]]
    plan = found.plan({item.name: item.example for item in found.example})
    with pytest.raises(CollectError) as info:
        collect(plan, limiter=RateLimiter(0.0))
    shown = "".join(traceback.format_exception(info.type, info.value, info.tb)) + repr(info.value)
    _assert_hidden(shown.encode(), KEYS[name], "오류")


def _check(name: str, key: str, ending: str, apis: FakeApis) -> KeyCheck | None:
    """대역이 정한 대로 끝나는 확인. 사람이 도중에 멈추면 결과가 없다."""
    _end(apis, ending)
    try:
        return check_key(name, value=key, enable=True)
    except KeyboardInterrupt:
        return None


@pytest.mark.parametrize("name", CHECKS)
def test_checking_a_key_does_not_show_or_keep_it(
    name: str, tmp_path: Path, apis: FakeApis, fake_time: FakeTime
) -> None:
    key = KEYS[name]
    for ending in ENDINGS:
        found = _check(name, key, ending, apis)
        assert (found is None) == (ending == "interrupt")
        assert found is None or (found["result"] == "ok") == (ending == "rows")
        _assert_hidden(json.dumps(found, ensure_ascii=False).encode(), key, f"{ending}의 결과")
        fake_time.now += 1.0
    assert set(apis.keys) == {key}
    assert len(apis.keys) == len(ENDINGS)
    # 확인만 한 키는 보관하지 않으므로 어느 파일에도 없다.
    assert not (tmp_path / "automaticrest-home" / "config" / "keys").exists()
    _assert_files_hide(tmp_path, key, name)


@pytest.mark.parametrize("ending", ["api-error", "url-error"])
def test_checking_an_encoded_portal_key_hides_both_forms(
    ending: str, tmp_path: Path, apis: FakeApis
) -> None:
    encoded = urllib.parse.quote(SYMBOL_KEY, safe="")
    found = _check("data.go.kr", encoded, ending, apis)
    assert set(apis.keys) == {SYMBOL_KEY}
    for key in (SYMBOL_KEY, encoded):
        _assert_hidden(json.dumps(found, ensure_ascii=False).encode(), key, "결과")
        _assert_files_hide(tmp_path, key, "data.go.kr")


@pytest.mark.parametrize("name", [name for name in KEYS if name != "db"])
def test_adding_and_listing_keys_does_not_show_them(name: str, tmp_path: Path) -> None:
    key = KEYS[name]
    shown = json.dumps([add_key(name, key, note="메모"), list_connections()])
    _assert_hidden(shown.encode(), key, "결과")
    with pytest.raises(KeyExistsError) as info:
        add_key(name, key)
    _assert_hidden(repr(info.value).encode(), key, "오류")
    _assert_files_hide(tmp_path, key, name)


@pytest.mark.parametrize("content", [b"\xff\xfe" + SYMBOL_KEY.encode(), SYMBOL_KEY.encode() * 2000])
def test_a_broken_key_file_is_reported_without_its_content(
    content: bytes,
    fresh_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = fresh_home / "config" / "keys" / "ecos.key"
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    for args in (["key", "status"], ["key", "status", "ecos"], ["collect", "ecos_key_statistic"]):
        for extra in ([], ["--json"]):
            assert main([*args, *extra]) == 1
            output = capsys.readouterr()
            _assert_hidden((output.out + output.err).encode(), SYMBOL_KEY, "출력")
    with pytest.raises(CollectError) as info:
        KeyStore().find("ecos")
    shown = "".join(traceback.format_exception(info.type, info.value, info.tb))
    _assert_hidden(shown.encode(), SYMBOL_KEY, "오류")


@pytest.mark.parametrize("name", ["fred", "krx", "ecos"])
def test_a_refused_key_is_not_shown_or_kept(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _set_key(monkeypatch, name, f"{SYMBOL_KEY} 가") == 2
    output = capsys.readouterr()
    assert output.err
    _assert_hidden((output.out + output.err).encode(), SYMBOL_KEY, "출력")
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows에는 pty가 없다")
def test_the_terminal_does_not_echo_the_key(fresh_home: Path) -> None:
    """진짜 터미널 대역(pty)에서 키를 붙여 넣고, 화면에 나온 글을 모두 본다."""
    import os
    import pty

    # 다른 프로그램이라 conftest의 대역이 닿지 않는다. 맥의 진짜 키체인에 쓰지 않게 여기서 끈다.
    code = """
from automaticrest import keys
from automaticrest.cli import main

keys.open_keychain = lambda _account: None
raise SystemExit(main(["key", "set", "ecos"]))
"""
    pid, terminal = pty.fork()
    if pid == 0:  # 자식 프로세스
        os.execv(sys.executable, [sys.executable, "-c", code])
    screen = b""
    typed = False
    while True:
        try:
            received = os.read(terminal, 1024)
        except OSError:  # 리눅스는 자식이 끝나면 EIO를 낸다.
            break
        if not received:
            break
        screen += received
        if not typed and "보이지 않습니다): ".encode() in screen:
            typed = True
            os.write(terminal, SYMBOL_KEY.encode() + b"\n")
    os.close(terminal)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0, screen.decode()
    shown = f"****{SYMBOL_KEY[-4:]}".encode()
    assert shown in screen
    _assert_hidden(screen.replace(shown, b""), SYMBOL_KEY, "화면")
    assert (fresh_home / "config" / "keys" / "ecos.key").read_text().strip() == SYMBOL_KEY


def test_the_json_error_does_not_show_the_key(
    apis: FakeApis, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _set_key(monkeypatch, "opendart", SYMBOL_KEY) == 0
    ConnectionStore().enable("opendart")
    capsys.readouterr()
    _end(apis, "api-error")
    assert main([*_collect_args("opendart_company"), "--json"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["name"] == "ApiError"
    assert "****" in error["message"]
    _assert_hidden(json.dumps(error, ensure_ascii=False).encode(), SYMBOL_KEY, "오류")
