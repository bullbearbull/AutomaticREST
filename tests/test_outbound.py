"""출구 테스트 — 켠 연결로만 보내기, 정해진 호스트로만 보내기, HTTPS 전송."""

from __future__ import annotations

import ast
import http.client
import io
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path

import pytest

import automaticrest
from automaticrest import outbound
from automaticrest.collect.client import (
    MAX_ERROR_BODY_BYTES,
    MAX_RESPONSE_BYTES,
    ApiCertificateError,
    ApiConnectionError,
    ApiLimitExceeded,
    ApiResponseTooLargeError,
    OutboundRequiredError,
    RateLimiter,
)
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
from automaticrest.limits import LimitStore, RequestLimitReached
from automaticrest.outbound import ConnectionDisabledError, Outbound
from tests.conftest import FakeTime, database_request, openfiscal_request

#: 모든 프리셋이 받는 모양의 지어낸 키(영문 소문자·숫자 32자).
TEST_KEY = "testkey1234567890testkey12345678"
HOST = "example.com"
WORLDBANK_URL = "https://api.worldbank.org/v2/country?format=json"

#: 연결마다 요청을 한 번 보내는 호출. `transport`를 `None`으로 주면 기본값을 쓴다.
REQUESTS: dict[str, Callable[[Outbound | None, RateLimiter], object]] = {
    "data.go.kr": lambda out, limiter: apt_trades(
        "11110", "202401", api_key=TEST_KEY, transport=out, limiter=limiter
    ),
    "db": lambda out, _limiter: database_request(TEST_KEY, out or Outbound("db")),
    "ecos": lambda out, limiter: EcosClient(
        TEST_KEY, transport=out, limiter=limiter
    ).key_statistic_list(),
    "edinet": lambda out, limiter: EdinetClient(TEST_KEY, transport=out, limiter=limiter).documents(
        "2024-06-25"
    ),
    "edinet_dl": lambda out, limiter: code_list(transport=out, limiter=limiter),
    "finlife": lambda out, limiter: FinlifeClient(TEST_KEY, transport=out, limiter=limiter).search(
        "depositProductsSearch", "020000"
    ),
    "fred": lambda out, limiter: FredClient(TEST_KEY, transport=out, limiter=limiter).search("gdp"),
    "kosis": lambda out, limiter: KosisClient(TEST_KEY, transport=out, limiter=limiter).search(
        "인구"
    ),
    "krx": lambda out, limiter: KrxClient(TEST_KEY, transport=out, limiter=limiter).daily(
        "idx/krx_dd_trd", "20240102"
    ),
    "law": lambda out, limiter: LawClient(TEST_KEY, transport=out, limiter=limiter).search("law"),
    "opendart": lambda out, limiter: OpenDartClient(
        TEST_KEY, transport=out, limiter=limiter
    ).company("00126380"),
    "openfiscal": lambda out, _limiter: openfiscal_request(TEST_KEY, out),
    "sec": lambda out, limiter: SecClient(
        f"{TEST_KEY}@example.com", transport=out, limiter=limiter
    ).company("320193"),
    "sec_www": lambda out, limiter: SecClient(
        f"{TEST_KEY}@example.com", transport=out, limiter=limiter
    ).tickers(),
    "twse": lambda out, limiter: TwseClient(transport=out, limiter=limiter).companies(),
    "worldbank": lambda out, limiter: WorldBankClient(transport=out, limiter=limiter).countries(),
}

#: 네트워크를 쓸 수 있는 모듈. 출구 말고는 쓰지 않는다.
NETWORK_MODULES = frozenset(
    {
        "aiohttp",
        "asyncio",
        "ctypes",
        "ftplib",
        "http",
        "httpx",
        "imaplib",
        "importlib",
        "multiprocessing",
        "poplib",
        "requests",
        "smtplib",
        "socket",
        "socketserver",
        "ssl",
        "subprocess",
        "urllib.request",
        "urllib3",
        "webbrowser",
        "xmlrpc",
    }
)


class _FakeResponse:
    """`OpenerDirector`가 돌려주는 응답 대역. 읽은 만큼 본문에서 덜어 낸다."""

    def __init__(self, body: bytes, status: int = 200, *, location: str | None = None) -> None:
        self._body = body
        self.status = status
        self.code = status
        self.msg = "OK"
        self.closed = False
        self._headers = Message()
        if location is not None:
            self._headers["Location"] = location

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:size], self._body[size:]
        return data

    def info(self) -> Message:
        return self._headers

    def geturl(self) -> str:
        return ""

    def close(self) -> None:
        self._body = b""
        self.closed = True

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        return None


class _FakeOpener:
    """`OpenerDirector.open` 대역 — 정해진 응답을 돌려주거나 오류를 낸다."""

    def __init__(
        self, *, response: _FakeResponse | None = None, error: Exception | None = None
    ) -> None:
        self._response = response
        self._error = error
        self.requests: list[str] = []
        self.request_objects: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _FakeResponse:
        self.requests.append(request.full_url)
        self.request_objects.append(request)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


@pytest.fixture
def opener(monkeypatch: pytest.MonkeyPatch) -> _FakeOpener:
    """실제로 보내는 자리를 대역으로 바꾸고, 소켓을 쓰면 실패하게 한다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    fake = _FakeOpener(error=urllib.error.URLError("연결하지 않음"))
    monkeypatch.setattr(outbound, "_OPENER", fake)
    monkeypatch.setattr(outbound, "_LOCAL_OPENER", fake)
    return fake


def test_every_connection_has_a_request_to_try() -> None:
    assert set(REQUESTS) == set(CONNECTIONS)


@pytest.mark.parametrize("name", list(REQUESTS))
def test_a_fresh_install_sends_nothing(name: str, opener: _FakeOpener, fresh_home: Path) -> None:
    with pytest.raises(ConnectionDisabledError) as info:
        REQUESTS[name](Outbound(name), RateLimiter(0.0))
    assert opener.requests == []
    assert f"automaticrest connection enable {name}" in str(info.value)
    assert TEST_KEY not in str(info.value)
    assert not (fresh_home / "config" / "connections").exists()


@pytest.mark.parametrize("name", [name for name in REQUESTS if name != "db"])
def test_a_collector_without_an_outbound_sends_nothing(name: str, opener: _FakeOpener) -> None:
    ConnectionStore().enable(name)
    with pytest.raises(OutboundRequiredError):
        REQUESTS[name](None, RateLimiter(0.0))
    assert opener.requests == []


@pytest.mark.parametrize("name", list(REQUESTS))
def test_only_the_enabled_connection_sends(name: str, opener: _FakeOpener) -> None:
    ConnectionStore().enable(name)
    for other in REQUESTS:
        expected = ApiConnectionError if other == name else ConnectionDisabledError
        with pytest.raises(expected):
            REQUESTS[other](Outbound(other), RateLimiter(0.0))
    assert {request.host for request in opener.request_objects} == {CONNECTIONS[name].host}


def test_the_address_in_an_error_hides_the_openfiscal_key(opener: _FakeOpener) -> None:
    ConnectionStore().enable("openfiscal")
    with pytest.raises(ApiConnectionError) as info:
        openfiscal_request(TEST_KEY, Outbound("openfiscal"))
    assert TEST_KEY in opener.requests[0]
    assert "Key=****&" in str(info.value)
    assert TEST_KEY not in str(info.value)


def test_disabling_while_collecting_stops_the_next_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ConnectionStore()
    store.enable("worldbank")
    first_page = b'[{"page":1,"pages":3},[{"id":"KOR","name":"Korea, Rep."}]]'
    requested: list[str] = []

    class _DisablingOpener:
        def open(self, request: urllib.request.Request, timeout: float) -> _FakeResponse:
            requested.append(request.full_url)
            store.disable("worldbank")
            return _FakeResponse(first_page)

    monkeypatch.setattr(outbound, "_OPENER", _DisablingOpener())
    client = WorldBankClient(transport=Outbound("worldbank"), limiter=RateLimiter(0.0))
    with pytest.raises(ConnectionDisabledError):
        client.countries()
    assert len(requested) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v2",
        "https://api.worldbank.org.example.com/v2",
        "https://api.worldbank.org@example.com/v2",
        "https://user@api.worldbank.org/v2",
        "https://api.worldbank.org:8443/v2",
        "https://example.com\\@api.worldbank.org/v2",
        "https://api.worldbank\n.org/v2",
        "https:///v2",
    ],
)
def test_an_enabled_connection_only_reaches_its_own_host(url: str, opener: _FakeOpener) -> None:
    ConnectionStore().enable("worldbank")
    with pytest.raises(ValueError) as info:
        Outbound("worldbank")(f"{url}?api_key={TEST_KEY}")
    assert opener.requests == []
    assert TEST_KEY not in str(info.value)


def test_an_enabled_connection_returns_the_response(monkeypatch: pytest.MonkeyPatch) -> None:
    ConnectionStore().enable("worldbank")
    fake = _FakeOpener(response=_FakeResponse(b"[]"))
    monkeypatch.setattr(outbound, "_OPENER", fake)
    assert Outbound("worldbank")(WORLDBANK_URL, 5.0) == (200, b"[]")
    assert fake.requests == [WORLDBANK_URL]


class _Answers:
    """`OpenerDirector.open` 대역 — 준비한 답을 차례로 준다. 상태가 200이 아니면 HTTP 오류다."""

    def __init__(self, *answers: int | tuple[int, str] | Exception) -> None:
        self._answers = list(answers)
        self.requests: list[str] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _FakeResponse:
        # 표준 라이브러리는 받은 요청 객체를 고쳐 쓰므로, 다시 보낼 때는 새 객체여야 한다.
        assert not hasattr(request, "used")
        request.used = True  # type: ignore[attr-defined]
        self.requests.append(request.full_url)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, retry_after = answer if isinstance(answer, tuple) else (answer, None)
        if status == 200:
            return _FakeResponse(b"[]")
        headers = Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        raise urllib.error.HTTPError(
            request.full_url, status, "error", headers, io.BytesIO(str(status).encode())
        )


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Answers]:
    """세계은행 연결을 켜고, 준비한 답을 차례로 주는 대역을 끼운다."""
    ConnectionStore().enable("worldbank")

    def use(*answers: int | tuple[int, str] | Exception) -> _Answers:
        fake = _Answers(*answers)
        monkeypatch.setattr(outbound, "_OPENER", fake)
        monkeypatch.setattr(outbound, "_LOCAL_OPENER", fake)
        return fake

    return use


@pytest.mark.parametrize(
    "trouble",
    [
        502,
        503,
        504,
        urllib.error.URLError("거절됨"),
        urllib.error.URLError(ssl.SSLError("끊김")),
        TimeoutError("늦음"),
        http.client.IncompleteRead(b"", 10),
        http.client.RemoteDisconnected("끊김"),
        http.client.BadStatusLine("?"),
    ],
    ids=lambda value: str(value) if isinstance(value, int) else type(value).__name__,
)
def test_a_passing_trouble_is_sent_again(
    trouble: int | Exception, answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    fake = answer(trouble, trouble, trouble, 200)
    assert Outbound("worldbank")(WORLDBANK_URL) == (200, b"[]")
    assert fake.requests == [WORLDBANK_URL] * 4
    assert fake_time.slept == [2.0, 5.0, 15.0]


def test_sending_again_ends_after_three_times(answer: Callable[..., _Answers]) -> None:
    fake = answer(503, 503, 503, 503, 200)
    assert Outbound("worldbank")(WORLDBANK_URL) == (503, b"503")
    assert len(fake.requests) == 4
    fake = answer(*[urllib.error.URLError("거절됨")] * 4, 200)
    with pytest.raises(ApiConnectionError):
        Outbound("worldbank")(WORLDBANK_URL)
    assert len(fake.requests) == 4


def test_a_certificate_error_is_not_sent_again(
    answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    fake = answer(urllib.error.URLError(ssl.SSLCertVerificationError(1, "확인하지 못함")), 200)
    with pytest.raises(ApiCertificateError, match=r"Install Certificates\.command") as info:
        Outbound("worldbank")(WORLDBANK_URL)
    assert "SSLCertVerificationError" in str(info.value)
    assert (fake.requests, fake_time.slept) == ([WORLDBANK_URL], [])


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_other_errors_are_not_sent_again(status: int, answer: Callable[..., _Answers]) -> None:
    fake = answer(status, 200)
    assert Outbound("worldbank")(WORLDBANK_URL) == (status, str(status).encode())
    assert len(fake.requests) == 1


def test_sending_again_waits_as_long_as_the_service_asks(
    answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    answer((503, "40"), (503, "1"), 200)
    assert Outbound("worldbank")(WORLDBANK_URL) == (200, b"[]")
    assert fake_time.slept == [40.0, 5.0]
    fake = answer((503, "61"), 200)
    assert Outbound("worldbank")(WORLDBANK_URL)[0] == 503
    assert len(fake.requests) == 1


def test_requests_sent_again_are_counted(
    answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    LimitStore().save("worldbank", {"day": 3})
    fake = answer(502, 502, 502, 200)
    with pytest.raises(RequestLimitReached):
        Outbound("worldbank")(WORLDBANK_URL)
    assert len(fake.requests) == 2


@pytest.mark.parametrize("name", list(REQUESTS))
def test_an_answer_over_the_limit_stops_at_once(
    name: str, answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    ConnectionStore().enable(name)
    fake = answer(429, 200)
    with pytest.raises(ApiLimitExceeded) as info:
        REQUESTS[name](Outbound(name), RateLimiter(0.0))
    assert (info.value.service, info.value.status, info.value.retry_at) == (name, 429, None)
    assert len(fake.requests) == 1
    assert fake_time.slept == []


@pytest.mark.parametrize("name", list(REQUESTS))
def test_the_time_to_try_again_is_told_and_kept(
    name: str, answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    ConnectionStore().enable(name)
    fake_time.now = float(int(fake_time.now))
    fake = answer((429, "600"), 200)
    with pytest.raises(ApiLimitExceeded, match="이후에 다시 할 수 있습니다") as info:
        REQUESTS[name](Outbound(name), RateLimiter(0.0))
    expected = datetime.fromtimestamp(fake_time.now + 600, timezone.utc)
    assert info.value.retry_at == expected
    # 그 시각까지는 새로 시작해도 보내지 않는다.
    with pytest.raises(RequestLimitReached) as again:
        REQUESTS[name](Outbound(name), RateLimiter(0.0))
    assert again.value.retry_at == expected
    assert len(fake.requests) == 1


def test_the_time_to_try_again_can_be_a_date(
    answer: Callable[..., _Answers], fake_time: FakeTime
) -> None:
    fake_time.now = datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp()
    answer((429, "Thu, 24 Dec 2026 01:00:00 GMT"))
    with pytest.raises(ApiLimitExceeded) as info:
        Outbound("worldbank")(WORLDBANK_URL)
    assert info.value.retry_at == datetime(2026, 12, 24, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("value", ["", "soon", "-5", "9" * 30, "Thu, 99 Dec 2026 01:00:00 GMT"])
def test_a_time_that_cannot_be_read_is_ignored(value: str, answer: Callable[..., _Answers]) -> None:
    answer((429, value), 200)
    with pytest.raises(ApiLimitExceeded) as info:
        Outbound("worldbank")(WORLDBANK_URL)
    assert info.value.retry_at is None
    assert Outbound("worldbank")(WORLDBANK_URL) == (200, b"[]")


def test_a_connection_turned_off_while_waiting_sends_nothing(
    answer: Callable[..., _Answers], fake_time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = answer(200, 200)
    out = Outbound("worldbank")
    out(WORLDBANK_URL)
    wait = fake_time.sleep

    def turn_off(seconds: float) -> None:
        wait(seconds)
        ConnectionStore().disable("worldbank")

    monkeypatch.setattr(fake_time, "sleep", turn_off)
    with pytest.raises(ConnectionDisabledError):
        out(WORLDBANK_URL)
    assert len(fake.requests) == 1


def test_an_unknown_connection_is_rejected() -> None:
    with pytest.raises(ValueError):
        Outbound("example")


def _imported_modules(source: str) -> set[str]:
    """소스가 들여오는 모듈 이름을 모은다(`from a import b`는 `a`와 `a.b`)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _network_modules(source: str) -> set[str]:
    """소스가 들여오는 모듈 가운데 네트워크를 쓸 수 있는 것."""
    return {
        name
        for name in _imported_modules(source)
        if any(name == module or name.startswith(f"{module}.") for module in NETWORK_MODULES)
    }


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.request",
        "from urllib import request",
        "from urllib.request import urlopen",
        "from http.client import HTTPSConnection",
        "def f():\n    import socket",
    ],
)
def test_the_import_check_finds_network_modules(source: str) -> None:
    assert _network_modules(source)


def test_only_the_outbound_module_can_use_the_network() -> None:
    root = Path(automaticrest.__file__).parent
    found = {
        path.relative_to(root).as_posix(): modules
        for path in root.rglob("*.py")
        if (modules := _network_modules(path.read_text(encoding="utf-8")))
    }
    # 키체인은 운영체제의 함수를 직접 부르지만 네트워크는 쓰지 않는다.
    assert found.pop("keychain.py") == {"ctypes"}
    assert list(found) == ["outbound.py"]


def _send(
    url: str,
    timeout: float,
    *,
    host: str,
    max_bytes: int = MAX_RESPONSE_BYTES,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, bytes]:
    """출구가 하는 것처럼 요청을 만들어 보낸다."""
    request = outbound._build_request(url, host=host, headers=headers)
    status, body, _retry_after = outbound._send(request, timeout, max_bytes=max_bytes)
    return status, body


def test_send_rejects_non_https_urls() -> None:
    with pytest.raises(ValueError) as info:
        _send("ftp://example.com/api/list.json", 5.0, host=HOST)
    assert "https" in str(info.value)


def test_send_keeps_the_key_out_of_the_scheme_error() -> None:
    with pytest.raises(ValueError) as info:
        _send(f"ftp://example.com/api/list.json?crtfc_key={TEST_KEY}", 5.0, host=HOST)
    assert TEST_KEY not in str(info.value)


def test_send_returns_body_and_status(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(response=_FakeResponse(b'{"status":"000"}'))
    monkeypatch.setattr(outbound, "_OPENER", opener)
    status, body = _send("https://example.com/api/company.json", 5.0, host=HOST)
    assert status == 200
    assert body == b'{"status":"000"}'


def test_send_sends_extra_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(response=_FakeResponse(b"{}"))
    monkeypatch.setattr(outbound, "_OPENER", opener)
    _send("https://example.com/api/list.json", 5.0, host=HOST, headers={"AUTH_KEY": TEST_KEY})
    request = opener.request_objects[0]
    assert request.get_header("Auth_key") == TEST_KEY
    assert request.get_header("User-agent") == f"automaticrest/{automaticrest.__version__}"


def test_send_sends_only_the_user_agent_without_extra_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = _FakeOpener(response=_FakeResponse(b"{}"))
    monkeypatch.setattr(outbound, "_OPENER", opener)
    _send("https://example.com/api/list.json", 5.0, host=HOST)
    assert opener.request_objects[0].header_items() == [
        ("User-agent", f"automaticrest/{automaticrest.__version__}")
    ]


def test_send_does_not_follow_a_302(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[str] = []

    def fake_https_open(handler: object, request: urllib.request.Request) -> _FakeResponse:
        requested.append(request.full_url)
        return _FakeResponse(b"moved body", 302, location="https://example.com/moved")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake_https_open)
    status, body = _send("https://example.com/api/list.json", 5.0, host=HOST)
    assert status == 302
    assert body == b"moved body"
    assert requested == ["https://example.com/api/list.json"]


def test_send_rejects_an_oversized_body(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(response=_FakeResponse(b"x" * 100))
    monkeypatch.setattr(outbound, "_OPENER", opener)
    with pytest.raises(ApiResponseTooLargeError):
        _send("https://example.com/api/corpCode.xml", 5.0, host=HOST, max_bytes=10)


def test_send_returns_http_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    error = urllib.error.HTTPError(
        "https://example.com/api/company.json",
        500,
        "server error",
        Message(),
        io.BytesIO(b'{"status":"900"}'),
    )
    monkeypatch.setattr(outbound, "_OPENER", _FakeOpener(error=error))
    status, body = _send("https://example.com/api/company.json", 5.0, host=HOST)
    assert status == 500
    assert body == b'{"status":"900"}'


def test_send_masks_the_key_in_connection_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = _FakeOpener(error=urllib.error.URLError("connection refused"))
    monkeypatch.setattr(outbound, "_OPENER", opener)
    url = f"https://opendart.fss.or.kr/api/list.json?crtfc_key={TEST_KEY}"
    with pytest.raises(ApiConnectionError) as info:
        _send(url, 5.0, host="opendart.fss.or.kr")
    assert TEST_KEY not in str(info.value)
    assert "crtfc_key=****" in str(info.value)


@pytest.mark.parametrize(
    ("make", "cause"),
    [
        (lambda note: urllib.error.URLError(socket.gaierror(-2, note)), "gaierror"),
        (lambda note: urllib.error.URLError(TimeoutError(note)), "TimeoutError"),
        (
            lambda note: urllib.error.URLError(ConnectionRefusedError(111, note)),
            "ConnectionRefusedError",
        ),
        (
            lambda note: urllib.error.URLError(ssl.SSLCertVerificationError(1, note)),
            "SSLCertVerificationError",
        ),
        (lambda note: ssl.SSLCertVerificationError(1, note), "SSLCertVerificationError"),
        (urllib.error.URLError, "URLError"),
        (TimeoutError, "TimeoutError"),
        (http.client.RemoteDisconnected, "RemoteDisconnected"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_connection_error_names_its_first_cause(
    make: Callable[[str], OSError], cause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbound, "_OPENER", _FakeOpener(error=make(f"글 {TEST_KEY}")))
    with pytest.raises(ApiConnectionError) as info:
        _send(f"https://{HOST}/api?api_key={TEST_KEY}", 5.0, host=HOST)
    assert info.value.cause == cause
    assert f"({cause}): https://{HOST}/api?api_key=****" in str(info.value)
    assert "글" not in str(info.value)
    assert TEST_KEY not in str(info.value)


def test_send_caps_a_large_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://example.com/api/list.json"
    body = b"x" * (MAX_ERROR_BODY_BYTES + 10)
    error = urllib.error.HTTPError(url, 429, "too many requests", Message(), io.BytesIO(body))
    monkeypatch.setattr(outbound, "_OPENER", _FakeOpener(error=error))
    status, received = _send(url, 5.0, host=HOST)
    assert status == 429
    assert len(received) == MAX_ERROR_BODY_BYTES


def test_send_caps_an_error_body_to_the_smaller_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/api/list.json"
    error = urllib.error.HTTPError(url, 429, "too many requests", Message(), io.BytesIO(b"abcdef"))
    monkeypatch.setattr(outbound, "_OPENER", _FakeOpener(error=error))
    status, received = _send(url, 5.0, host=HOST, max_bytes=4)
    assert status == 429
    assert received == b"abcd"
