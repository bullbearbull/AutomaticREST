"""화면이 부르는 함수 테스트 — 연결 목록, 키 넣기, 키 확인. 네트워크와 실제 키는 쓰지 않는다."""

from __future__ import annotations

import io
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from email.message import Message
from http.client import BadStatusLine
from pathlib import Path
from typing import Any

import pytest

from automaticrest import outbound
from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import MissingApiKeyError
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.key_setup import CHECKS, add_key, check_key, list_connections, unlock_keys
from automaticrest.keys import (
    KeyDetails,
    KeyExistsError,
    KeyLockedError,
    KeyStore,
    KeyStoreError,
)
from automaticrest.limits import LimitStore
from automaticrest.outbound import ConnectionDisabledError
from tests.conftest import FakeKeychain
from tests.fake_apis import FakeApis, FakeResponse

KEY = "abcdefghij0123456789abcdefghij01"
OTHER = "zyxwvutsrq9876543210zyxwvutsrq98"
CONTACT = "someone@example.com"
SHOWN = [name for name in CONNECTIONS if name != "db"]
WITH_KEY = [name for name in SHOWN if CONNECTIONS[name].key_env is not None]


class Replies:
    """정해 둔 답 하나를 돌려주는 서비스. 받은 요청을 적어 둔다."""

    def __init__(self) -> None:
        self.status = 200
        self.body = b""
        self.headers = Message()
        self.error: BaseException | None = None
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> FakeResponse:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.status != 200:
            raise urllib.error.HTTPError(
                request.full_url, self.status, "", self.headers, io.BytesIO(self.body)
            )
        return FakeResponse(self.body)


@pytest.fixture(autouse=True)
def service(monkeypatch: pytest.MonkeyPatch) -> Replies:
    """출구에 끼우는 가짜 서비스. 환경 변수의 키도 지운다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    fake = Replies()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)
    return fake


def _key(name: str) -> str:
    return CONTACT if CONNECTIONS[name].key_label == "연락처" else KEY


def _info(name: str) -> dict[str, object]:
    return next(dict(found) for found in list_connections() if found["connection"] == name)


# 목록


def test_every_connection_but_the_database_is_listed() -> None:
    found = list_connections()
    assert [each["connection"] for each in found] == SHOWN
    assert json.loads(json.dumps(found)) == found
    assert not any(each["enabled"] for each in found)
    assert {each["key"] for each in found if each["needs_key"]} == {"missing"}
    assert [each["connection"] for each in found if not each["needs_key"]] == [
        "edinet_dl",
        "twse",
        "worldbank",
    ]
    assert {each["key"] for each in found if not each["needs_key"]} == {None}


@pytest.mark.parametrize("name", WITH_KEY)
def test_every_key_tells_how_to_get_it(name: str) -> None:
    info = _info(name)
    assert info["signup_note"]
    if CONNECTIONS[name].key_label == "연락처":
        assert info["signup_url"] is None
    else:
        assert str(info["signup_url"]).startswith("https://")


def test_the_state_of_a_saved_key() -> None:
    expires = date.today() + timedelta(days=40)
    KeyStore().save("sec", CONTACT, KeyDetails(date(2026, 1, 2), expires, "메모"))
    ConnectionStore().enable("sec_www")
    for name, shared in (("sec", None), ("sec_www", "sec")):
        info = _info(name)
        assert (info["key"], info["stored_in"]) == ("saved", "file")
        assert (info["issued_on"], info["expires_on"]) == ("2026-01-02", expires.isoformat())
        assert info["days_left"] == 40
        assert info["shares_key_with"] == shared
        assert info["enabled"] is (name == "sec_www")
        assert info["key_label"] == "연락처"


def test_the_place_of_a_key(keychain: FakeKeychain, monkeypatch: pytest.MonkeyPatch) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setenv(CONNECTIONS["krx"].key_env or "", KEY)
    assert _info("ecos")["stored_in"] == "keychain"
    assert _info("krx")["stored_in"] == "environment"


def test_keys_that_cannot_be_read_do_not_hide_the_others(
    keychain: FakeKeychain, fresh_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    KeyStore().save("ecos", KEY)
    monkeypatch.setenv(CONNECTIONS["krx"].key_env or "", KEY)
    keychain.locked = True
    states = {each["connection"]: each["key"] for each in list_connections()}
    assert (states["ecos"], states["krx"], states["worldbank"]) == ("locked", "saved", None)
    assert keychain.windows == 0
    keychain.locked = False
    keychain.items = dict.fromkeys(keychain.items, b"?")
    states = {each["connection"]: each["key"] for each in list_connections()}
    assert (states["ecos"], states["krx"]) == ("unreadable", "saved")


def test_unlocking_asks_the_person_once(keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    keychain.locked = True
    found = {each["connection"]: each["key"] for each in unlock_keys()}
    assert (found["ecos"], keychain.windows) == ("saved", 1)
    keychain.locked, keychain.answer = True, "거부"
    with pytest.raises(KeyLockedError):
        unlock_keys()


def test_unlocking_without_a_keychain_only_lists() -> None:
    assert unlock_keys() == list_connections()


# 넣기


@pytest.mark.parametrize("name", WITH_KEY)
def test_a_key_is_added_without_turning_the_connection_on(name: str) -> None:
    info = add_key(name, f" {_key(name)}\n", issued_on=date(2026, 1, 2), expires_on="2028-12-31")
    assert (info["connection"], info["key"], info["enabled"]) == (name, "saved", False)
    assert (info["issued_on"], info["expires_on"]) == ("2026-01-02", "2028-12-31")
    assert _key(name) not in json.dumps(info)
    assert KeyStore().require(name) == _key(name)


def test_empty_dates_are_unknown() -> None:
    info = add_key("ecos", KEY, issued_on="", expires_on=" ", note=" 회사 ")
    assert (info["issued_on"], info["expires_on"], info["days_left"]) == (None, None, None)
    found = KeyStore().find("ecos")
    assert found is not None
    assert found.details.memo == "회사"


@pytest.mark.parametrize("place", ["file", "keychain", "environment"])
def test_a_key_that_exists_is_not_replaced(
    place: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if place == "keychain":
        request.getfixturevalue("keychain")
    if place == "environment":
        monkeypatch.setenv(CONNECTIONS["sec"].key_env or "", CONTACT)
    else:
        KeyStore().save("sec", CONTACT)
    # 키를 함께 쓰는 연결로 넣어도 같은 키다.
    for name in ("sec", "sec_www"):
        with pytest.raises(KeyExistsError) as caught:
            add_key(name, "other@example.com")
        assert "example.com" not in str(caught.value)
    assert KeyStore().require("sec") == CONTACT


def test_an_old_key_file_counts_as_a_key(
    keychain: FakeKeychain, fresh_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = fresh_home / "config" / "keys"
    folder.mkdir(parents=True)
    (folder / "ecos.key").write_text(f"{KEY}\n", encoding="ascii")
    with pytest.raises(KeyExistsError):
        add_key("ecos", OTHER)
    assert (KeyStore().require("ecos"), keychain.items) == (KEY, {})


def test_nothing_is_written_over_a_keychain_that_cannot_be_read(keychain: FakeKeychain) -> None:
    KeyStore().save("ecos", KEY)
    before = dict(keychain.items)
    keychain.locked = True
    with pytest.raises(KeyLockedError, match="key allow"):
        add_key("krx", OTHER)
    assert (keychain.items, keychain.windows) == (before, 0)
    keychain.locked = False
    broken = dict.fromkeys(keychain.items, b"?")
    keychain.items = dict(broken)
    with pytest.raises(KeyStoreError):
        add_key("krx", OTHER)
    assert keychain.items == broken


@pytest.mark.parametrize(
    ("name", "value", "more"),
    [
        ("ecos", "abc def", {}),
        ("ecos", "", {}),
        ("ecos", KEY, {"expires_on": KEY}),
        ("ecos", KEY, {"note": f"키는 {KEY}"}),
        ("ecos", KEY, {"issued_on": "2028-01-01", "expires_on": "2027-01-01"}),
        ("worldbank", KEY, {}),
        ("db", KEY, {}),
    ],
)
def test_a_wrong_form_is_refused_without_repeating_it(
    name: str, value: str, more: dict[str, Any]
) -> None:
    with pytest.raises(ValueError) as caught:
        add_key(name, value, **more)
    assert KEY not in str(caught.value)
    assert KeyStore().find("ecos") is None


@pytest.fixture(params=["keychain", "file"])
def storage(request: pytest.FixtureRequest) -> str:
    """키를 두는 곳. 맥의 키체인과, 다른 곳에서 쓰는 파일."""
    if request.param == "keychain":
        request.getfixturevalue("keychain")
    return str(request.param)


def test_only_one_of_many_threads_adds_the_key(storage: str) -> None:
    values = [f"{KEY}{number:02}" for number in range(8)]

    def add(value: str) -> str | None:
        try:
            add_key("ecos", value)
        except KeyExistsError:
            return None
        return value

    with ThreadPoolExecutor(8) as pool:
        kept = [value for value in pool.map(add, values) if value is not None]
    found = KeyStore().find("ecos")
    assert found is not None
    assert (kept, found.source) == ([found.key.secret], storage)


def test_threads_that_add_different_keys_keep_them_all(storage: str) -> None:
    names = [name for name in WITH_KEY if CONNECTIONS[name].key_from is None]
    with ThreadPoolExecutor(8) as pool:
        listed = [pool.submit(list_connections) for _ in range(4)]
        list(pool.map(lambda name: add_key(name, _key(name)), names))
    assert all(len(each.result()) == len(SHOWN) for each in listed)
    kept = {each["connection"]: each["stored_in"] for each in list_connections() if each["key"]}
    assert kept == dict.fromkeys(WITH_KEY, storage)


# 확인


def test_every_key_can_be_checked() -> None:
    assert set(CHECKS) == {name for name in WITH_KEY if CONNECTIONS[name].key_from is None}


@pytest.mark.parametrize("name", CHECKS)
def test_a_good_key_is_checked_with_one_small_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apis = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", apis)
    found = check_key(name, value=f" {_key(name)} ", enable=True)
    assert (found["connection"], found["result"], found["retry_at"]) == (name, "ok", None)
    assert found["signup_url"] == CONNECTIONS[name].signup_url
    assert CONNECTIONS[name].title in found["message"]
    assert json.loads(json.dumps(found)) == found
    assert apis.keys == [_key(name)]
    assert ConnectionStore().is_enabled(name)
    # 확인만 하고 보관하지 않는다.
    assert KeyStore().find(name) is None
    actions = [json.loads(record.body)["action"] for record in AuditLog().read(100)]
    assert actions.count("request") == 2


def _json(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode()


def _portal(code: str, message: str) -> bytes:
    header = {"errMsg": message, "returnAuthMsg": message, "returnReasonCode": code}
    return _json({"OpenAPI_ServiceResponse": {"cmmMsgHeader": header}})


#: 서비스마다의 답 — 연결, HTTP 상태, 본문, 결과, 글에 있어야 하는 것.
ANSWERS = [
    ("data.go.kr", 403, _portal("30", "등록되지 않은 서비스키"), "needs_approval", "활용신청"),
    ("data.go.kr", 200, _portal("32", "UNREGISTERED_IP_ERROR"), "needs_approval", "활용신청"),
    ("data.go.kr", 401, b"Unauthorized", "needs_approval", "활용신청"),
    ("data.go.kr", 200, _portal("31", "DEADLINE_HAS_EXPIRED"), "wrong", "DEADLINE"),
    ("data.go.kr", 200, _portal("22", "LIMITED_NUMBER"), "limited", "LIMITED_NUMBER"),
    ("data.go.kr", 500, b"Unexpected errors", "unreachable", "500"),
    (
        "ecos",
        200,
        _json({"RESULT": {"CODE": "INFO-100", "MESSAGE": "인증키가 유효하지 않습니다."}}),
        "wrong",
        "유효하지 않습니다",
    ),
    ("ecos", 200, _json({"RESULT": {"CODE": "INFO-200", "MESSAGE": "없음"}}), "ok", "ECOS"),
    ("ecos", 200, _json({"RESULT": {"CODE": "ERROR-600", "MESSAGE": "DB"}}), "unreachable", "600"),
    ("ecos", 200, _json({"RESULT": {"CODE": "ERROR-602", "MESSAGE": "과도"}}), "limited", "과도"),
    ("ecos", 200, b"<html>", "unreachable", "invalid-response"),
    ("edinet", 200, _json({"StatusCode": 401, "message": "Access denied"}), "wrong", "denied"),
    ("edinet", 200, _json({"metadata": {"status": "400", "message": "x"}}), "unreachable", "400"),
    ("finlife", 200, _json({"result": {"err_cd": "010", "err_msg": "미등록"}}), "wrong", "미등록"),
    ("finlife", 200, _json({"result": {"err_cd": "021", "err_msg": "x"}}), "needs_approval", "IP"),
    ("finlife", 200, _json({"result": {"err_cd": "020", "err_msg": "초과"}}), "limited", "초과"),
    (
        "fred",
        400,
        _json({"error_code": 400, "error_message": "The value for variable api_key is not …"}),
        "wrong",
        "api_key",
    ),
    (
        "fred",
        400,
        _json({"error_code": 400, "error_message": "The series does not exist."}),
        "unreachable",
        "series",
    ),
    ("kosis", 200, _json({"err": "11", "errMsg": "유효하지않은 인증키"}), "wrong", "인증키"),
    ("kosis", 200, _json({"err": "42", "errMsg": "제한된 IP"}), "needs_approval", "제한"),
    ("krx", 401, _json({"respCode": "401", "respMsg": "Unauthorized Key"}), "wrong", "Key"),
    (
        "krx",
        401,
        _json({"respCode": "401", "respMsg": "Unauthorized API Call"}),
        "needs_approval",
        "활용신청",
    ),
    ("krx", 429, b"", "limited", "한도"),
    ("law", 200, _json({"result": "실패", "msg": "IP주소 등록"}), "needs_approval", "OC"),
    ("opendart", 200, _json({"status": "010", "message": "등록되지"}), "wrong", "등록되지"),
    ("opendart", 200, _json({"status": "012", "message": "접근"}), "needs_approval", "IP"),
    ("opendart", 200, _json({"status": "013", "message": "없음"}), "ok", "OpenDART"),
    ("opendart", 200, _json({"status": "800", "message": "점검"}), "unreachable", "점검"),
    (
        "openfiscal",
        200,
        _json({"RESULT": {"CODE": "ERROR-290", "MESSAGE": "유효하지 않습니다.\\n신청하십시오."}}),
        "wrong",
        "유효하지 않습니다. 신청하십시오.",
    ),
    ("sec", 403, b"<html>", "unreachable", "거절"),
]


@pytest.mark.parametrize(
    ("name", "status", "body", "result", "text"),
    ANSWERS,
    ids=[f"{name}-{result}-{number}" for number, (name, _, _, result, _) in enumerate(ANSWERS)],
)
def test_the_answer_of_the_service_decides_the_result(
    name: str, status: int, body: bytes, result: str, text: str, service: Replies
) -> None:
    service.status, service.body = status, body
    KeyStore().save(name, _key(name))
    ConnectionStore().enable(name)
    found = check_key(name)
    assert (found["result"], found["connection"]) == (result, name)
    assert text in found["message"]
    assert "\n" not in found["message"]
    assert len(service.requests) == 1


def test_a_service_that_is_busy_is_asked_only_once(service: Replies) -> None:
    service.status = 503
    assert check_key("ecos", value=KEY, enable=True)["result"] == "unreachable"
    assert len(service.requests) == 1


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (urllib.error.URLError(socket.gaierror(-2, "이름")), "gaierror"),
        (TimeoutError(), "TimeoutError"),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "x")), "Install Certificates"),
        (BadStatusLine("x"), "BadStatusLine"),
    ],
    ids=["unknown-host", "timeout", "certificate", "bad-status-line"],
)
def test_a_service_that_cannot_be_reached(
    error: BaseException, text: str, service: Replies
) -> None:
    service.error = error
    found = check_key("ecos", value=KEY, enable=True)
    assert found["result"] == "unreachable"
    assert text in found["message"]
    assert "https://" not in found["message"]
    assert "\n" not in found["message"]


def test_the_time_to_try_again_is_told(service: Replies) -> None:
    service.status = 429
    service.headers["Retry-After"] = "600"
    first = check_key("ecos", value=KEY, enable=True)
    # 서비스가 알려 준 시각까지는 확인하는 요청도 보내지 않는다.
    second = check_key("ecos", value=KEY)
    assert first["result"] == second["result"] == "limited"
    assert first["retry_at"] is not None
    assert first["retry_at"] == second["retry_at"]
    assert len(service.requests) == 1


def test_a_check_counts_toward_the_limit(service: Replies) -> None:
    service.body = _json({"RESULT": {"CODE": "INFO-200", "MESSAGE": ""}})
    LimitStore().save("ecos", {"day": 1})
    assert check_key("ecos", value=KEY, enable=True)["result"] == "ok"
    found = check_key("ecos", value=KEY)
    assert (found["result"], len(service.requests)) == ("limited", 1)
    assert found["retry_at"] is not None


@pytest.mark.parametrize("name", ["fred", "ecos", "sec"])
def test_a_key_of_the_wrong_shape_is_not_sent(name: str, service: Replies) -> None:
    value = "Not A Key 1234"
    found = check_key(name, value=value, enable=True)
    assert found["result"] == "wrong"
    assert value not in found["message"]
    assert service.requests == []
    # 보내지 않을 것이면 연결도 켜지 않는다.
    assert not ConnectionStore().is_enabled(name)


def test_an_off_connection_is_used_only_when_asked(service: Replies) -> None:
    KeyStore().save("ecos", KEY)
    with pytest.raises(ConnectionDisabledError):
        check_key("ecos")
    assert service.requests == []
    assert not ConnectionStore().is_enabled("ecos")


def test_a_check_needs_a_key(service: Replies, keychain: FakeKeychain) -> None:
    with pytest.raises(MissingApiKeyError):
        check_key("ecos", enable=True)
    KeyStore().save("krx", KEY)
    keychain.locked = True
    with pytest.raises(KeyLockedError):
        check_key("ecos", enable=True)
    assert not ConnectionStore().is_enabled("ecos")
    assert (service.requests, keychain.windows) == ([], 0)


@pytest.mark.parametrize("name", ["db", "worldbank", "sec_www", "없는 연결"])
def test_connections_without_their_own_key_are_not_checked(name: str, service: Replies) -> None:
    with pytest.raises(ValueError):
        check_key(name, value=CONTACT, enable=True)
    assert service.requests == []
    assert not any(each["enabled"] for each in list_connections())


def test_a_check_that_cannot_be_recorded_is_not_sent(
    service: Replies, monkeypatch: pytest.MonkeyPatch
) -> None:
    ConnectionStore().enable("ecos")

    def fail(*_args: object, **_kwargs: object) -> str:
        raise AuditLogError("기록하지 못함")

    monkeypatch.setattr(AuditLog, "request_started", fail)
    with pytest.raises(AuditLogError):
        check_key("ecos", value=KEY)
    assert service.requests == []


def test_many_threads_can_check_together(monkeypatch: pytest.MonkeyPatch) -> None:
    apis = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", apis)
    with ThreadPoolExecutor(len(CHECKS)) as pool:
        found = list(pool.map(lambda name: check_key(name, value=_key(name), enable=True), CHECKS))
    assert [each["result"] for each in found] == ["ok"] * len(CHECKS)
    assert [each["connection"] for each in found] == list(CHECKS)
    assert len(apis.requests) == len(CHECKS)


def test_the_records_tell_who_checked(service: Replies) -> None:
    service.body = _json({"RESULT": {"CODE": "INFO-200", "MESSAGE": ""}})
    log = AuditLog(via="screen")
    add_key("ecos", KEY, audit=log)
    check_key("ecos", enable=True, audit=log)
    actors = [json.loads(record.body)["actor"] for record in AuditLog().read(100)]
    assert {actor["via"] for actor in actors} == {"screen"}


def test_the_check_asks_for_little(service: Replies) -> None:
    """한 해, 한 줄, 하루처럼 작은 조건으로 묻는다."""
    service.body = b"?"
    wanted = {
        "data.go.kr": {"numOfRows": "1"},
        "fred": {"observation_start": "2020-01-01", "observation_end": "2020-12-31"},
        "law": {"display": "1"},
        "openfiscal": {"OJ_YY": "2023"},
    }
    for name in [*wanted, "edinet"]:
        check_key(name, value=KEY, enable=True)
        query = dict(
            urllib.parse.parse_qsl(urllib.parse.urlsplit(service.requests[-1].full_url).query)
        )
        assert wanted.get(name, {}).items() <= query.items()
    assert date.fromisoformat(query["date"]).isoweekday() == 7
    assert date.fromisoformat(query["date"]) < date.today()
