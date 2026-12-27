"""감사 로그에 API 키와 조회한 내용이 남지 않는지 보는 테스트.

요청이 어떻게 끝나든 설정 폴더 아래의 모든 파일과 출력에서 가짜 키를 찾는다. 네트워크와 실제
키는 쓰지 않는다.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import io
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path

import pytest

from automaticrest import outbound
from automaticrest.cli import main
from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.apt_trade import apt_trades
from automaticrest.collect.presets.ecos import EcosClient
from automaticrest.collect.presets.edinet import EdinetClient, code_list
from automaticrest.collect.presets.finlife import FinlifeClient
from automaticrest.collect.presets.fred import FredClient
from automaticrest.collect.presets.kosis import KosisClient
from automaticrest.collect.presets.krx import KrxClient
from automaticrest.collect.presets.law_go_kr import LawClient
from automaticrest.collect.presets.opendart import OpenDartClient
from automaticrest.collect.presets.sec import SecClient
from automaticrest.collect.presets.twse import TwseClient
from automaticrest.collect.presets.worldbank import WorldBankClient
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.outbound import Outbound
from tests.conftest import database_request, openfiscal_request

#: 가짜 키의 알맹이 — 어떤 형태로 남아도 이 글자가 보이면 키가 남은 것이다.
KEY_HEAD = "fakekey0fakekey1"
KEY_TAIL = "fakekey2fakekey3"
#: 영문 소문자·숫자 32자 — FRED와 KRX가 받는 모양.
PLAIN_KEY = KEY_HEAD + KEY_TAIL
#: 주소에 실을 때 인코딩되는 기호가 든 키.
SYMBOL_KEY = f"{KEY_HEAD}+/{KEY_TAIL}=="
#: 키 대신 받는 이메일.
CONTACT = f"{KEY_HEAD}@{KEY_TAIL}.example"
#: 조회 조건에 넣는 낱말 — 기록에 그대로 남으면 안 된다.
WORD = "zebra777"

#: 연결마다 (키, 요청을 한 번 보내는 호출).
REQUESTS: dict[str, tuple[str, Callable[[Outbound], object]]] = {
    "data.go.kr": (
        SYMBOL_KEY,
        lambda out: apt_trades(
            "11110", "202401", api_key=SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)
        ),
    ),
    "db": (SYMBOL_KEY, lambda out: database_request(SYMBOL_KEY, out)),
    "ecos": (
        SYMBOL_KEY,
        lambda out: EcosClient(
            SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)
        ).statistic_item_list(WORD),
    ),
    "edinet": (
        SYMBOL_KEY,
        lambda out: EdinetClient(SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)).values(
            WORD.upper()
        ),
    ),
    "edinet_dl": (
        PLAIN_KEY,
        lambda out: code_list(transport=out, limiter=RateLimiter(0.0)),
    ),
    "finlife": (
        SYMBOL_KEY,
        lambda out: FinlifeClient(SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)).search(
            "depositProductsSearch", "020000"
        ),
    ),
    "fred": (
        PLAIN_KEY,
        lambda out: FredClient(PLAIN_KEY, transport=out, limiter=RateLimiter(0.0)).search(WORD),
    ),
    "kosis": (
        SYMBOL_KEY,
        lambda out: KosisClient(SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)).search(WORD),
    ),
    "krx": (
        PLAIN_KEY,
        lambda out: KrxClient(PLAIN_KEY, transport=out, limiter=RateLimiter(0.0)).daily(
            "idx/krx_dd_trd", "20240102"
        ),
    ),
    "law": (
        SYMBOL_KEY,
        lambda out: LawClient(SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)).search(
            "law", query=WORD
        ),
    ),
    "opendart": (
        SYMBOL_KEY,
        lambda out: OpenDartClient(SYMBOL_KEY, transport=out, limiter=RateLimiter(0.0)).company(
            "00126380"
        ),
    ),
    "openfiscal": (SYMBOL_KEY, lambda out: openfiscal_request(SYMBOL_KEY, out, WORD)),
    "sec": (
        CONTACT,
        lambda out: SecClient(CONTACT, transport=out, limiter=RateLimiter(0.0)).facts(
            "320193", f"us-gaap/{WORD}"
        ),
    ),
    "sec_www": (
        CONTACT,
        lambda out: SecClient(CONTACT, transport=out, limiter=RateLimiter(0.0)).tickers(),
    ),
    "twse": (
        PLAIN_KEY,
        lambda out: TwseClient(transport=out, limiter=RateLimiter(0.0)).companies(),
    ),
    "worldbank": (
        PLAIN_KEY,
        lambda out: WorldBankClient(transport=out, limiter=RateLimiter(0.0)).indicators(),
    ),
}


class _Response(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200


def _echo(url: str, key: str) -> str:
    """요청 주소와, 키가 원문과 인코딩 형태로 섞인 글."""
    return f"{url} 원문 {key} 인코딩 {urllib.parse.quote(key, safe='')}"


def _raise(error: BaseException) -> _Response:
    raise error


#: 요청이 끝나는 방법. 응답과 오류의 글에는 모두 주소와 키를 싣는다.
ENDINGS: dict[str, Callable[[str, str], _Response]] = {
    "response": lambda url, key: _Response(_echo(url, key).encode()),
    "http-error": lambda url, key: _raise(
        urllib.error.HTTPError(
            url, 500, _echo(url, key), Message(), io.BytesIO(_echo(url, key).encode())
        )
    ),
    "url-error": lambda url, key: _raise(urllib.error.URLError(_echo(url, key))),
    "timeout": lambda url, key: _raise(TimeoutError(_echo(url, key))),
    "certificate": lambda url, key: _raise(
        urllib.error.URLError(ssl.SSLCertVerificationError(1, _echo(url, key)))
    ),
    "unknown-host": lambda url, key: _raise(
        urllib.error.URLError(socket.gaierror(-2, _echo(url, key)))
    ),
    "bad-status-line": lambda url, key: _raise(http.client.BadStatusLine(_echo(url, key))),
    "line-too-long": lambda url, key: _raise(http.client.LineTooLong(_echo(url, key))),
    "incomplete-read": lambda url, key: _raise(
        http.client.IncompleteRead(_echo(url, key).encode(), 10)
    ),
    "invalid-url": lambda url, key: _raise(http.client.InvalidURL(_echo(url, key))),
    "interrupt": lambda url, key: _raise(KeyboardInterrupt(_echo(url, key))),
}


class _Opener:
    """`OpenerDirector.open` 대역 — 정해진 방법으로 요청을 끝낸다."""

    def __init__(self, key: str, ending: Callable[[str, str], _Response]) -> None:
        self._key = key
        self._ending = ending
        self.count = 0

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        self.count += 1
        return self._ending(request.full_url, self._key)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """소켓을 쓰면 실패하게 하고, 실패한 요청을 다시 보내지 않게 한다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(outbound, "RETRY_DELAYS", ())


def _files(home: Path) -> dict[str, bytes]:
    """설정 폴더 아래의 모든 파일 이름과 내용."""
    return {
        path.relative_to(home).as_posix(): path.read_bytes()
        for path in home.rglob("*")
        if path.is_file()
    }


def _assert_no_key(home: Path, key: str) -> None:
    """모든 파일의 이름과 내용에 키의 원문, base64, 보통 해시가 없는지 본다."""
    files = _files(home)
    assert any(name.startswith("audit/") for name in files)
    digest = hashlib.sha256(key.encode())
    hidden = [
        KEY_HEAD.encode(),
        KEY_TAIL.encode(),
        base64.b64encode(key.encode()).rstrip(b"=")[:-1].lower(),
        digest.hexdigest().encode(),
        digest.digest(),
    ]
    for name, content in files.items():
        for text in hidden:
            assert text not in name.encode().lower()
            assert text not in content
            assert text not in content.lower()


def _use(opener: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """실제로 보내는 자리를 대역으로 바꾼다."""
    monkeypatch.setattr(outbound, "_OPENER", opener)
    monkeypatch.setattr(outbound, "_LOCAL_OPENER", opener)


def _run(name: str, ending: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, _Opener]:
    """연결로 요청을 한 번 보내고, 어떤 오류로 끝나도 넘어간다."""
    key, send = REQUESTS[name]
    opener = _Opener(key, ENDINGS[ending])
    _use(opener, monkeypatch)
    with contextlib.suppress(Exception, KeyboardInterrupt):
        send(Outbound(name))
    return key, opener


def test_every_connection_is_tried() -> None:
    assert set(REQUESTS) == set(CONNECTIONS)


@pytest.mark.parametrize("ending", list(ENDINGS))
@pytest.mark.parametrize("name", list(REQUESTS))
def test_no_file_keeps_the_key(
    name: str,
    ending: str,
    fresh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ConnectionStore().enable(name)
    key, opener = _run(name, ending, monkeypatch)
    assert opener.count == 1
    _assert_no_key(fresh_home, key)
    assert main(["audit", "show"]) == 0
    assert main(["audit", "verify"]) == 0
    output = capsys.readouterr()
    assert output.out
    assert KEY_HEAD not in output.out + output.err
    assert KEY_TAIL not in output.out + output.err


@pytest.mark.parametrize("name", list(REQUESTS))
def test_a_blocked_request_does_not_keep_the_key(
    name: str, fresh_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, opener = _run(name, "response", monkeypatch)
    assert opener.count == 0
    _assert_no_key(fresh_home, key)


@pytest.mark.parametrize("name", list(REQUESTS))
def test_the_log_does_not_keep_the_address_or_the_conditions(
    name: str, fresh_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[urllib.request.Request] = []

    class _Recorder:
        def open(self, request: urllib.request.Request, timeout: float) -> _Response:
            sent.append(request)
            return _Response(b"")

    ConnectionStore().enable(name)
    _use(_Recorder(), monkeypatch)
    with contextlib.suppress(Exception):  # 빈 응답이라 프리셋마다 다른 오류가 난다.
        REQUESTS[name][1](Outbound(name))
    path, _, query = sent[0].selector.partition("?")
    kept = b"\n".join(_files(fresh_home).values())
    assert CONNECTIONS[name].host.encode() in kept
    # 요청을 API마다 세는 서비스는 센 횟수 옆에 API의 이름을 적는다.
    assert path.encode() not in kept.replace(CONNECTIONS[name].counted_as(path).encode(), b"")
    assert WORD.encode() not in kept
    for pair in query.split("&"):
        if pair:
            assert pair.encode() not in kept
