"""감사 로그 테스트 — 남기는 칸, 해시, 더하기만 하는 것, 검사."""

from __future__ import annotations

import http.client
import io
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import closing
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from automaticrest import audit, files, outbound
from automaticrest.audit import (
    AuditLog,
    AuditLogError,
    PieceRef,
    chain_hash,
    content_mac,
    request_content,
)
from automaticrest.cli import main
from automaticrest.collect.client import (
    MAX_ERROR_BODY_BYTES,
    ApiConnectionError,
    ApiResponseTooLargeError,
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
from automaticrest.limits import LimitError
from automaticrest.outbound import ConnectionDisabledError, Outbound
from tests.conftest import database_request, openfiscal_request

SECRET = bytes(range(32))
URL = "https://api.worldbank.org/v2/country/KOR/indicator/SP.POP.TOTL?format=json&page=1"

#: 연결마다 (방법, 호스트, 경로, 조건) 말고는 키만 다른 요청을 보내는 호출.
REQUESTS: dict[str, Callable[[str, Outbound], object]] = {
    "db": database_request,
    "data.go.kr": lambda key, out: apt_trades(
        "11110", "202401", api_key=key, transport=out, limiter=RateLimiter(0.0)
    ),
    "ecos": lambda key, out: EcosClient(
        key, transport=out, limiter=RateLimiter(0.0)
    ).statistic_search("722Y001", "M", "202601", "202612"),
    "edinet": lambda key, out: EdinetClient(key, transport=out, limiter=RateLimiter(0.0)).documents(
        "2024-06-25"
    ),
    "edinet_dl": lambda _key, out: code_list(transport=out, limiter=RateLimiter(0.0)),
    "finlife": lambda key, out: FinlifeClient(key, transport=out, limiter=RateLimiter(0.0)).search(
        "depositProductsSearch", "020000"
    ),
    "fred": lambda key, out: FredClient(key, transport=out, limiter=RateLimiter(0.0)).search("gdp"),
    "kosis": lambda key, out: KosisClient(key, transport=out, limiter=RateLimiter(0.0)).search(
        "인구"
    ),
    "krx": lambda key, out: KrxClient(key, transport=out, limiter=RateLimiter(0.0)).daily(
        "idx/krx_dd_trd", "20240102"
    ),
    "law": lambda key, out: LawClient(key, transport=out, limiter=RateLimiter(0.0)).search("law"),
    "opendart": lambda key, out: OpenDartClient(
        key, transport=out, limiter=RateLimiter(0.0)
    ).company("00126380"),
    "openfiscal": openfiscal_request,
    "sec": lambda key, out: SecClient(
        f"{key}@example.com", transport=out, limiter=RateLimiter(0.0)
    ).company("320193"),
    "sec_www": lambda key, out: SecClient(
        f"{key}@example.com", transport=out, limiter=RateLimiter(0.0)
    ).tickers(),
    "twse": lambda _key, out: TwseClient(transport=out, limiter=RateLimiter(0.0)).companies(),
    "worldbank": lambda _key, out: WorldBankClient(
        transport=out, limiter=RateLimiter(0.0)
    ).countries(),
}


class _Response(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200


class _Opener:
    """`OpenerDirector.open` 대역 — 본문을 돌려주거나 오류를 낸다. 보낸 요청을 모은다."""

    def __init__(self, body: bytes = b"[]", error: BaseException | None = None) -> None:
        self._body = body
        self._error = error
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        self.requests.append(request)
        if self._error is not None:
            raise self._error
        return _Response(self._body)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """소켓을 쓰면 실패하게 하고, 실패한 요청을 다시 보내지 않게 한다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(outbound, "RETRY_DELAYS", ())


@pytest.fixture
def use_opener(monkeypatch: pytest.MonkeyPatch) -> Callable[[_Opener], _Opener]:
    """실제로 보내는 자리를 대역으로 바꾼다."""

    def use(opener: _Opener) -> _Opener:
        monkeypatch.setattr(outbound, "_OPENER", opener)
        monkeypatch.setattr(outbound, "_LOCAL_OPENER", opener)
        return opener

    return use


@pytest.fixture
def log_path(fresh_home: Path) -> Path:
    return fresh_home / "audit" / "audit.sqlite3"


@pytest.fixture
def mark_path(fresh_home: Path) -> Path:
    return fresh_home / "config" / "audit-mark.json"


@pytest.fixture
def secret_path(fresh_home: Path) -> Path:
    return fresh_home / "config" / "audit-secret.json"


def _records(log_path: Path) -> list[dict[str, Any]]:
    """로그 파일에 있는 기록을 차례로 읽는다(읽은 일을 남기지 않는다)."""
    with closing(sqlite3.connect(log_path)) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT body FROM records ORDER BY seq")]


def _requests(log_path: Path) -> list[dict[str, Any]]:
    return [record for record in _records(log_path) if record["action"] == "request"]


def _outline(log_path: Path) -> list[tuple[str, str]]:
    return [(record["action"], record["result"]) for record in _records(log_path)]


def _enable(name: str = "worldbank") -> None:
    ConnectionStore().enable(name)


def _fill(count: int) -> None:
    """기록을 `count`개 더한다."""
    log = AuditLog()
    for _ in range(count):
        log.request_blocked("worldbank", "api.worldbank.org")


def _block(folder: Path) -> None:
    """폴더 자리에 파일을 두어 그 안에 아무것도 쓰지 못하게 한다."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("")


# 요청마다 남기는 기록


def test_a_request_is_recorded_before_and_after(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    seen: list[list[tuple[str, str]]] = []

    class _Looking(_Opener):
        def open(self, request: urllib.request.Request, timeout: float) -> _Response:
            seen.append(_outline(log_path))
            return super().open(request, timeout)

    use_opener(_Looking(b"[1, 2]"))
    assert Outbound("worldbank")(URL) == (200, b"[1, 2]")
    assert seen[0][-1] == ("request", "sending")
    sending, received = _requests(log_path)
    assert sending.keys() == {
        "format",
        "chain_format",
        "time",
        "action",
        "result",
        "actor",
        "request_id",
        "connection",
        "destination",
        "attempt",
        "sent_bytes",
        "content_mac",
        "mac_format",
        "mac_key_id",
    }
    assert received.keys() == {
        "format",
        "chain_format",
        "time",
        "action",
        "result",
        "actor",
        "request_id",
        "connection",
        "destination",
        "attempt",
        "elapsed_ms",
        "status",
        "received_bytes",
    }
    assert received["request_id"] == sending["request_id"]
    assert received["result"] == "received"
    assert (received["status"], received["received_bytes"]) == (200, 6)
    for record in (sending, received):
        assert (record["format"], record["chain_format"]) == (4, 1)
        assert record["attempt"] == 1
        assert record["connection"] == "worldbank"
        assert record["destination"] == "api.worldbank.org"
        assert record["actor"]["account"]
        assert record["actor"]["via"] == "python"
        assert record["time"].endswith("+00:00")


def test_every_record_of_a_request_names_its_piece(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    piece = PieceRef("worldbank_data", "run_1", 3)
    use_opener(_Opener())
    with pytest.raises(ConnectionDisabledError):
        Outbound("worldbank", piece=piece)(URL)
    _enable()
    Outbound("worldbank", piece=piece)(URL)
    use_opener(_Opener(error=urllib.error.URLError("거절됨")))
    with pytest.raises(ApiConnectionError):
        Outbound("worldbank", piece=piece)(URL)
    records = _requests(log_path)
    assert [record["result"] for record in records] == [
        "blocked",
        "sending",
        "received",
        "sending",
        "failed",
    ]
    for record in records:
        named = (record["dataset"], record["run_id"], record["piece_no"])
        assert named == ("worldbank_data", "run_1", 3)


def test_a_request_sent_again_is_a_new_request(
    log_path: Path, monkeypatch: pytest.MonkeyPatch, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    monkeypatch.setattr(outbound, "RETRY_DELAYS", (1.0, 1.0))
    use_opener(_Opener(error=urllib.error.URLError("거절됨")))
    with pytest.raises(ApiConnectionError):
        Outbound("worldbank")(URL)
    records = _requests(log_path)
    assert [(record["result"], record["attempt"]) for record in records] == [
        ("sending", 1),
        ("failed", 1),
        ("sending", 2),
        ("failed", 2),
        ("sending", 3),
        ("failed", 3),
    ]
    assert len({record["request_id"] for record in records}) == 3


def test_an_http_error_is_recorded_with_its_status(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    body = io.BytesIO(b"x" * (MAX_ERROR_BODY_BYTES + 1))
    use_opener(_Opener(error=urllib.error.HTTPError(URL, 503, "busy", Message(), body)))
    Outbound("worldbank")(URL)
    record = _requests(log_path)[-1]
    assert (record["result"], record["status"]) == ("received", 503)
    assert record["received_bytes"] == MAX_ERROR_BODY_BYTES


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (urllib.error.URLError("거절됨"), ApiConnectionError),
        (TimeoutError("늦음"), ApiConnectionError),
        (http.client.BadStatusLine("?"), http.client.BadStatusLine),
        (http.client.IncompleteRead(b"", 5), http.client.IncompleteRead),
        (http.client.LineTooLong("header"), http.client.LineTooLong),
        (http.client.InvalidURL("빈칸"), http.client.InvalidURL),
        (RuntimeError("뜻밖"), RuntimeError),
        (KeyboardInterrupt(), KeyboardInterrupt),
        (SystemExit(3), SystemExit),
    ],
    ids=lambda value: value.__name__ if isinstance(value, type) else type(value).__name__,
)
def test_a_request_that_ends_with_an_error_is_recorded(
    error: BaseException,
    raised: type[BaseException],
    log_path: Path,
    use_opener: Callable[[_Opener], _Opener],
) -> None:
    _enable()
    use_opener(_Opener(error=error))
    with pytest.raises(raised) as info:
        Outbound("worldbank")(URL)
    if raised is not ApiConnectionError:
        assert info.value is error
    sending, failed = _requests(log_path)
    assert failed["request_id"] == sending["request_id"]
    assert (failed["result"], failed["error"]) == ("failed", raised.__name__)
    assert ("cause" in failed) == (raised is ApiConnectionError)
    assert "status" not in failed


def test_a_failed_connection_is_recorded_with_its_cause(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    causes = [socket.gaierror(-2, "글"), ssl.SSLCertVerificationError(1, "글")]
    for cause in causes:
        use_opener(_Opener(error=urllib.error.URLError(cause)))
        with pytest.raises(ApiConnectionError):
            Outbound("worldbank")(URL)
    failed = [record for record in _requests(log_path) if record["result"] == "failed"]
    assert [(record["error"], record["cause"]) for record in failed] == [
        ("ApiConnectionError", "gaierror"),
        ("ApiCertificateError", "SSLCertVerificationError"),
    ]
    assert "글" not in json.dumps(failed, ensure_ascii=False)


def test_a_response_that_breaks_while_reading_is_recorded(
    log_path: Path, monkeypatch: pytest.MonkeyPatch, use_opener: Callable[[_Opener], _Opener]
) -> None:
    def too_large(*_args: object) -> bytes:
        raise ApiResponseTooLargeError("너무 큼")

    _enable()
    use_opener(_Opener())
    monkeypatch.setattr(outbound, "read_limited", too_large)
    with pytest.raises(ApiResponseTooLargeError):
        Outbound("worldbank")(URL)
    assert _requests(log_path)[-1]["error"] == "ApiResponseTooLargeError"


def test_a_blocked_request_is_recorded(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    opener = use_opener(_Opener())
    with pytest.raises(ConnectionDisabledError):
        Outbound("worldbank")(URL)
    assert opener.requests == []
    (record,) = _records(log_path)
    assert (record["action"], record["result"]) == ("request", "blocked")
    assert (record["connection"], record["destination"]) == ("worldbank", "api.worldbank.org")
    assert "content_mac" not in record


def test_a_refused_address_leaves_no_request_record(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    opener = use_opener(_Opener())
    with pytest.raises(ValueError):
        Outbound("worldbank")("https://example.com/v2")
    assert opener.requests == []
    assert _requests(log_path) == []


# 기록하지 못할 때


@pytest.mark.parametrize("folder", ["audit", "config"])
def test_nothing_is_sent_when_the_log_cannot_be_written(
    folder: str,
    fresh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_opener: Callable[[_Opener], _Opener],
) -> None:
    monkeypatch.setattr(ConnectionStore, "is_enabled", lambda _store, _name: True)
    opener = use_opener(_Opener())
    _block(fresh_home / folder)
    # 보낸 횟수도 `config`에 적으므로, 그 폴더에 쓰지 못하면 거기에서 먼저 멈춘다.
    with pytest.raises(AuditLogError if folder == "audit" else LimitError):
        Outbound("worldbank")(URL)
    assert opener.requests == []


def test_nothing_is_sent_when_the_mark_cannot_be_written(
    mark_path: Path, monkeypatch: pytest.MonkeyPatch, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    monkeypatch.setattr(files, "_REPLACE_DELAYS", ())
    mark_path.unlink()
    mark_path.mkdir()
    opener = use_opener(_Opener())
    with pytest.raises(AuditLogError):
        Outbound("worldbank")(URL)
    assert opener.requests == []


def _break_log(log_path: Path) -> None:
    """이어서 쓸 수 없게 로그 파일을 SQLite가 아닌 것으로 바꾼다."""
    log_path.write_bytes(b"not a database" * 100)


def test_a_response_that_cannot_be_recorded_is_an_error(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    class _Breaking(_Opener):
        def open(self, request: urllib.request.Request, timeout: float) -> _Response:
            _break_log(log_path)
            return super().open(request, timeout)

    _enable()
    use_opener(_Breaking())
    with pytest.raises(AuditLogError):
        Outbound("worldbank")(URL)


def test_the_original_error_is_kept_when_it_cannot_be_recorded(
    log_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    class _Breaking(_Opener):
        def open(self, request: urllib.request.Request, timeout: float) -> _Response:
            _break_log(log_path)
            raise KeyboardInterrupt

    _enable()
    use_opener(_Breaking())
    with pytest.raises(KeyboardInterrupt):
        Outbound("worldbank")(URL)


def test_a_file_that_is_briefly_in_use_is_replaced_later(
    monkeypatch: pytest.MonkeyPatch, mark_path: Path
) -> None:
    replace = os.replace
    failures = [PermissionError("사용 중"), PermissionError("사용 중")]

    def busy(source: Path, target: Path) -> None:
        if failures:
            raise failures.pop()
        replace(source, target)

    monkeypatch.setattr(files, "_REPLACE_DELAYS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(os, "replace", busy)
    _fill(1)
    assert json.loads(mark_path.read_text(encoding="utf-8"))["seq"] == 1
    assert [path.name for path in mark_path.parent.iterdir()] == [mark_path.name]


# 연결을 켜고 끈 일


def test_turning_a_connection_on_and_off_is_recorded(log_path: Path) -> None:
    store = ConnectionStore()
    store.enable("worldbank")
    store.enable("worldbank")
    store.disable("worldbank")
    store.disable("worldbank")
    records = _records(log_path)
    assert _outline(log_path) == [
        ("connection.enable", "changing"),
        ("connection.enable", "changed"),
        ("connection.disable", "changed"),
    ]
    assert {record["connection"] for record in records} == {"worldbank"}


def test_a_connection_stays_off_when_it_cannot_be_recorded(fresh_home: Path) -> None:
    _block(fresh_home / "audit")
    store = ConnectionStore()
    with pytest.raises(AuditLogError):
        store.enable("worldbank")
    assert not store.is_enabled("worldbank")


def test_a_connection_is_turned_back_off_when_the_end_cannot_be_recorded(
    log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touch = Path.touch

    def touch_and_break(path: Path, *args: Any, **kwargs: Any) -> None:
        touch(path, *args, **kwargs)
        if path.name == "worldbank.enabled":
            _break_log(log_path)

    monkeypatch.setattr(Path, "touch", touch_and_break)
    store = ConnectionStore()
    with pytest.raises(AuditLogError):
        store.enable("worldbank")
    assert not store.is_enabled("worldbank")


def test_a_connection_turns_off_even_when_it_cannot_be_recorded(
    log_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _enable()
    _break_log(log_path)
    assert main(["connection", "disable", "worldbank"]) == 1
    assert not ConnectionStore().is_enabled("worldbank")
    captured = capsys.readouterr()
    assert "연결은 껐습니다" in captured.err
    assert "감사 로그를 쓰지 못했습니다" in captured.err


def test_a_failed_enable_is_recorded(fresh_home: Path, log_path: Path) -> None:
    _block(fresh_home / "config" / "connections")
    with pytest.raises(OSError):
        _enable()
    assert _outline(log_path)[-1] == ("connection.enable", "failed")


# 요청 내용과 해시


def test_the_content_and_the_hash_have_a_fixed_shape() -> None:
    content = request_content(
        "get",
        "API.worldbank.org",
        "/v2/country/KOR/indicator/SP.POP.TOTL?per_page=1000&format=json&page=1&date=2020:2021",
    )
    assert content == (
        b"GET\napi.worldbank.org\n/v2/country/KOR/indicator/SP.POP.TOTL\n"
        b"date=2020%3A2021\nformat=json\npage=1\nper_page=1000"
    )
    assert content_mac(SECRET, "req_1", content) == (
        "fc9826f4fb11fafed953aa98965a32d272467fb82ba82ff7207e47b665999f2b"
    )


def test_a_key_in_the_path_is_left_out() -> None:
    target = "/api/StatisticSearch/a%2Bb%2F/json/kr/1/100/722Y001/M/202601/202612"
    content = request_content("GET", "ecos.bok.or.kr", target, key_segment=3)
    assert content == (
        b"GET\necos.bok.or.kr\n/api/StatisticSearch/json/kr/1/100/722Y001/M/202601/202612"
    )
    assert content_mac(SECRET, "req_1", content) == (
        "815d44ea27e95f2a0ae531748a1f87d9b263b5ef0fd35492c6ad9b8efeb3a904"
    )


def test_only_the_place_of_the_key_is_left_out() -> None:
    content = request_content("GET", "h", "/p?OC=law&target=law&%4FC=law", key_param="OC")
    assert content == b"GET\nh\n/p\ntarget=law"


@pytest.mark.parametrize(
    ("target", "lines"),
    [
        ("/a%20b/%ea%b0%80?q=%EA%B0%80", ["/a%20b/%EA%B0%80", "q=%EA%B0%80"]),
        ("/p?q=a+b", ["/p", "q=a%20b"]),
        ("/p?q=a%2Bb", ["/p", "q=a%2Bb"]),
        ("/p?q=~a-b.c_d!", ["/p", "q=~a-b.c_d%21"]),
        ("/p?b=2&a=2&b=1&a=1", ["/p", "a=2", "a=1", "b=2", "b=1"]),
        ("/p?a=&&b", ["/p", "a=", "b="]),
        ("/p?q=1%3D2=3", ["/p", "q=1%3D2%3D3"]),
        ("/p?q=%FF", ["/p", "q=%FF"]),
        ("/p?", ["/p"]),
        ("/가?q=나", ["/%EA%B0%80", "q=%EB%82%98"]),
        ("/p?q=\ud800", ["/p", "q=%ED%A0%80"]),
    ],
)
def test_the_content_does_not_depend_on_how_the_address_was_encoded(
    target: str, lines: list[str]
) -> None:
    assert request_content("GET", "h", target).decode().split("\n") == ["GET", "h", *lines]


def test_the_chain_has_a_fixed_shape() -> None:
    first = chain_hash("log_1", 1, bytes(32), b'{"request_id":"req_1","result":"sending"}')
    assert first.hex() == "c55fbb5bd5486e780dd744023bc341345b3dbc3add4c5fea362a08eed3557071"
    second = chain_hash("log_1", 2, first, b'{"request_id":"req_1","result":"received"}')
    assert second.hex() == "659043a6000c7591a72ed60206abbeef3cc6c9c2cb4bb9743e919299e1cfd2de"


def _content_of(name: str, request: urllib.request.Request) -> bytes:
    connection = CONNECTIONS[name]
    return request_content(
        request.get_method(),
        request.host,
        request.selector,
        key_param=connection.key_param,
        key_segment=connection.key_segment,
    )


@pytest.mark.parametrize("name", list(CONNECTIONS))
def test_the_content_of_every_connection_leaves_the_key_out(
    name: str, use_opener: Callable[[_Opener], _Opener]
) -> None:
    keys = ["firstkey00000000firstkey00000000", "otherkey11111111otherkey11111111"]
    contents = []
    for key in keys:
        _enable(name)
        opener = use_opener(_Opener(error=urllib.error.URLError("연결하지 않음")))
        with pytest.raises(ApiConnectionError):
            REQUESTS[name](key, Outbound(name))
        (request,) = opener.requests
        sent = request.full_url + str(request.header_items())
        assert (key in sent) == (CONNECTIONS[name].key_env is not None)
        contents.append(_content_of(name, request))
        assert key.encode() not in contents[-1]
    assert contents[0] == contents[1]


def test_the_recorded_hash_matches_the_sent_request(
    log_path: Path, secret_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    opener = use_opener(_Opener())
    for _ in range(2):
        Outbound("worldbank")(URL)
    saved = json.loads(secret_path.read_text(encoding="utf-8"))
    started = [record for record in _requests(log_path) if record["result"] == "sending"]
    content = _content_of("worldbank", opener.requests[0])
    for record in started:
        assert record["mac_format"] == 1
        secret = bytes.fromhex(saved["secrets"][record["mac_key_id"]])
        assert record["content_mac"] == content_mac(secret, record["request_id"], content)
        assert record["sent_bytes"] == len(content)
    assert started[0]["content_mac"] != started[1]["content_mac"]
    assert started[0]["mac_key_id"] == started[1]["mac_key_id"]


def test_a_lost_secret_is_replaced_under_a_new_name(
    log_path: Path, secret_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    use_opener(_Opener())
    Outbound("worldbank")(URL)
    secret_path.unlink()
    Outbound("worldbank")(URL)
    names = [record["mac_key_id"] for record in _requests(log_path) if "mac_key_id" in record]
    assert len(set(names)) == 2


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"current": "k1"}',
        '{"current": "k1", "secrets": {"k1": "00"}}',
        '{"current": "k1", "secrets": {"k1": "zz"}}',
    ],
)
def test_a_broken_secret_file_stops_requests_and_is_kept(
    text: str, secret_path: Path, use_opener: Callable[[_Opener], _Opener]
) -> None:
    _enable()
    secret_path.write_text(text, encoding="utf-8")
    opener = use_opener(_Opener())
    with pytest.raises(AuditLogError):
        Outbound("worldbank")(URL)
    assert opener.requests == []
    assert secret_path.read_text(encoding="utf-8") == text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows의 권한은 폴더를 따른다")
def test_the_files_are_only_for_my_account(
    log_path: Path,
    mark_path: Path,
    secret_path: Path,
    use_opener: Callable[[_Opener], _Opener],
) -> None:
    _enable()
    use_opener(_Opener())
    Outbound("worldbank")(URL)
    for path in (log_path, mark_path, secret_path):
        assert path.stat().st_mode & 0o777 == 0o600


# 더하기만 하는 것


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE records SET body = '{}' WHERE seq = 2",
        "DELETE FROM records WHERE seq = 2",
        "DELETE FROM records",
        "INSERT OR REPLACE INTO records VALUES (2, '{}', '')",
        "INSERT INTO records VALUES (9, '{}', '')",
        "UPDATE log SET id = 'log_x'",
        "DELETE FROM log",
        "INSERT INTO log VALUES ('log_x')",
    ],
)
def test_the_file_refuses_changes(statement: str, log_path: Path) -> None:
    _fill(3)
    with (
        closing(sqlite3.connect(log_path)) as db,
        pytest.raises(sqlite3.IntegrityError, match="고치거나 지울 수 없습니다"),
    ):
        db.execute(statement)
    assert len(_records(log_path)) == 3
    assert AuditLog().verify().status == "ok"


def test_programs_can_record_at_the_same_time(log_path: Path) -> None:
    code = (
        "from automaticrest.audit import AuditLog\n"
        "for _ in range(25): AuditLog().request_blocked('worldbank', 'api.worldbank.org')\n"
    )
    programs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(4)]
    assert [program.wait(timeout=60) for program in programs] == [0, 0, 0, 0]
    assert _outline(log_path) == [("request", "blocked")] * 100
    check = AuditLog().verify()
    assert (check.status, check.count) == ("ok", 100)


# 검사


def _tamper(log_path: Path, *statements: str) -> None:
    """검사가 알아내는지 보려고 파일을 직접 바꾼다."""
    with closing(sqlite3.connect(log_path)) as db:
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall():
            db.execute(f"DROP TRIGGER {name}")
        for statement in statements:
            db.execute(statement)
        db.commit()


def _rebuild_chain(log_path: Path) -> None:
    """기록에 맞춰 이어진 해시를 모두 다시 만든다."""
    with closing(sqlite3.connect(log_path)) as db:
        (log_id,) = db.execute("SELECT id FROM log").fetchone()
        previous = bytes(32)
        for seq, body in db.execute("SELECT seq, body FROM records ORDER BY seq").fetchall():
            previous = chain_hash(log_id, seq, previous, body.encode())
            db.execute("UPDATE records SET chain = ? WHERE seq = ?", (previous.hex(), seq))
        db.commit()


def test_verify_accepts_an_untouched_log(log_path: Path) -> None:
    assert AuditLog().verify().status == "ok"
    assert not log_path.exists()
    _fill(5)
    check = AuditLog().verify()
    assert (check.status, check.count) == ("ok", 5)
    assert len(_records(log_path)) == 5


@pytest.mark.parametrize(
    ("statement", "intact"),
    [
        ("UPDATE records SET body = replace(body, 'blocked', 'sending') WHERE seq = 3", 2),
        ("UPDATE records SET chain = 'zz' WHERE seq = 3", 2),
        ("DELETE FROM records WHERE seq = 3", 2),
        ("DELETE FROM records WHERE seq = 1", 0),
        ("UPDATE log SET id = 'log_x'", 0),
    ],
)
def test_verify_finds_a_changed_record(statement: str, intact: int, log_path: Path) -> None:
    _fill(5)
    _tamper(log_path, statement)
    check = AuditLog().verify()
    assert (check.status, check.count) == ("broken", intact)
    assert f"{intact + 1}번" in check.message


def test_verify_finds_a_rebuilt_log(log_path: Path) -> None:
    _fill(5)
    _tamper(log_path, "UPDATE records SET body = replace(body, 'blocked', 'sending') WHERE seq = 3")
    _rebuild_chain(log_path)
    assert AuditLog().verify().status == "broken"


@pytest.mark.parametrize("statement", ["DELETE FROM records WHERE seq > 3", "DELETE FROM records"])
def test_verify_finds_a_shortened_log_even_after_more_records(
    statement: str, log_path: Path
) -> None:
    _fill(5)
    _tamper(log_path, statement)
    assert AuditLog().verify().status == "broken"
    _fill(4)
    assert ("audit.mark", "mismatch") in _outline(log_path)
    assert AuditLog().verify().status == "broken"


def test_verify_finds_a_removed_log_even_after_more_records(log_path: Path) -> None:
    _fill(5)
    log_path.unlink()
    assert AuditLog().verify().status == "broken"
    _fill(6)
    noted = _records(log_path)[0]
    assert (noted["action"], noted["result"]) == ("audit.mark", "mismatch")
    assert noted["mark"]["seq"] == 5
    assert AuditLog().verify().status == "broken"


@pytest.mark.parametrize("text", [None, "", "[]", "{}", '{"log_id": "a", "seq": "x", "chain": ""}'])
def test_verify_cannot_tell_without_the_mark(
    text: str | None, log_path: Path, mark_path: Path
) -> None:
    _fill(3)
    if text is None:
        mark_path.unlink()
    else:
        mark_path.write_text(text, encoding="utf-8")
    assert AuditLog().verify().status == "unknown"
    _fill(1)
    assert _outline(log_path)[3:] == [("audit.mark", "missing"), ("request", "blocked")]
    check = AuditLog().verify()
    assert check.status == "unknown"
    assert "4번" in check.message


@pytest.mark.parametrize("stopped_at", ["_insert", "_last_mark"])
def test_a_program_that_stops_at_the_first_record_is_not_a_problem(
    stopped_at: str, log_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_json = audit._write_json

    def stop(*_args: object) -> None:
        raise OSError("멈춤")

    def stop_at_the_last_mark(path: Path, data: Mapping[str, object]) -> None:
        if data.get("seq") == 1:
            stop()
        write_json(path, data)

    with monkeypatch.context() as patch:
        if stopped_at == "_insert":
            patch.setattr(AuditLog, "_insert", stop)
        else:
            patch.setattr(audit, "_write_json", stop_at_the_last_mark)
        with pytest.raises(AuditLogError):
            _fill(1)
    left = _outline(log_path)
    assert left == ([] if stopped_at == "_insert" else [("request", "blocked")])
    assert AuditLog().verify().status == "ok"
    _fill(1)
    assert _outline(log_path) == [*left, ("request", "blocked")]
    assert AuditLog().verify().status == "ok"


def test_a_mark_behind_the_log_is_not_a_problem(log_path: Path, mark_path: Path) -> None:
    _fill(2)
    behind = mark_path.read_text(encoding="utf-8")
    _fill(1)
    mark_path.write_text(behind, encoding="utf-8")
    assert AuditLog().verify().status == "ok"
    _fill(1)
    assert _outline(log_path) == [("request", "blocked")] * 4
    assert AuditLog().verify().status == "ok"


# 읽기


def test_reading_returns_the_last_records_and_is_recorded(log_path: Path) -> None:
    assert AuditLog().read(5) == []
    assert not log_path.exists()
    _fill(4)
    records = AuditLog().read(2)
    assert [record.seq for record in records] == [3, 4]
    assert json.loads(records[0].body)["result"] == "blocked"
    last = _records(log_path)[-1]
    assert (last["action"], last["result"], last["count"]) == ("audit.read", "done", 2)


def test_reading_an_empty_file_returns_nothing(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True)
    log_path.touch()
    assert AuditLog().read(5) == []
    assert AuditLog().verify().status == "ok"


def test_a_mark_with_an_impossible_number_is_reported_as_an_error(mark_path: Path) -> None:
    _fill(1)
    saved = json.loads(mark_path.read_text(encoding="utf-8"))
    mark_path.write_text(json.dumps({**saved, "seq": 2**80}), encoding="utf-8")
    with pytest.raises(AuditLogError):
        AuditLog().verify()
    with pytest.raises(AuditLogError):
        _fill(1)


@pytest.mark.parametrize("limit", [0, -1])
def test_reading_needs_a_positive_limit(limit: int) -> None:
    with pytest.raises(ValueError):
        AuditLog().read(limit)
