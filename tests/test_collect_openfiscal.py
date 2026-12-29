"""열린재정 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.catalog import CATALOG
from automaticrest.collect import client as collect_client
from automaticrest.collect.client import (
    MASK,
    ApiConnectionError,
    ApiError,
    ApiLimitExceeded,
    MissingApiKeyError,
    RateLimiter,
    TooManyPagesError,
)
from automaticrest.collect.presets import openfiscal
from automaticrest.collect.presets.openfiscal import (
    APIS,
    BASE_URL,
    KEY_ENV_VAR,
    ROWS_PER_REQUEST,
    SERVICE,
    OpenFiscalClient,
    collect_openfiscal,
)

TEST_KEY = "test-key-1234567890"
SYMBOL_KEY = "ab+cd/ef=gh"
ENCODED_KEY = urllib.parse.quote(SYMBOL_KEY, safe="")
API = openfiscal.REVENUE_STRUCTURE
OK_MESSAGE = "정상 처리되었습니다."
NO_DATA_MESSAGE = "해당하는 데이터가 없습니다."

#: API마다 필요한 검색 인자를 채운 예.
ARGS: dict[str, dict[str, str]] = {
    openfiscal.REVENUE_STRUCTURE: {"ACNT_YR": "2024"},
    openfiscal.NATIONAL_TAX_REVENUE: {"ACNT_YR": "2024"},
    openfiscal.BUDGET_BY_PROGRAM: {"FSCL_YY": "2026"},
    openfiscal.SPENDING_OF_PROGRAMS: {"FSCL_YY": "2024", "OFFC_CD": "069"},
    openfiscal.NATIONAL_DEBT: {"OJ_YY": "2024"},
    openfiscal.STATE_PROPERTY: {"OJ_YY": "2024"},
}


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


def _row(year: str = "2024", value: str = "1,000") -> dict[str, Any]:
    return {"ACNT_YR": year, "BDG_FND_DIV_NM": "예산", "SUM_NASS_TREV_BDG_AMT": value}


def _head(
    total: int | None, code: str = "INFO-000", message: str = OK_MESSAGE
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if total is not None:
        items.append({"list_total_count": total})
    items.append({"RESULT": {"CODE": code, "MESSAGE": message}})
    return items


def _page(
    rows: Sequence[object],
    total: int | None = None,
    *,
    api: str = API,
    code: str = "INFO-000",
    message: str = OK_MESSAGE,
) -> dict[str, Any]:
    return {api: [{"head": _head(total, code, message)}, {"row": list(rows)}]}


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


class RaisingTransport:
    """준비한 예외를 그대로 내고 받은 주소를 기록한다."""

    def __init__(self, factory: Callable[[str], Exception]) -> None:
        self._factory = factory
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        raise self._factory(url)


def _client(transport: FakeTransport, key: str = TEST_KEY) -> OpenFiscalClient:
    return OpenFiscalClient(key, transport=transport, limiter=RateLimiter(0.0))


def test_request_url_has_the_documented_shape() -> None:
    transport = FakeTransport([_json(_page([_row()], 1))])
    _client(transport).rows(API, ACNT_YR="2024")
    url = transport.urls[0]
    assert url.startswith(f"{BASE_URL}/{API}?")
    query = _query(url)
    assert query["Key"] == [TEST_KEY]
    assert query["Type"] == ["json"]
    assert query["pIndex"] == ["1"]
    assert query["pSize"] == ["1000"]
    assert query["ACNT_YR"] == ["2024"]
    assert ROWS_PER_REQUEST == 1000


def test_the_request_encodes_the_key_in_the_query() -> None:
    transport = FakeTransport([_json(_page([_row()], 1))])
    _client(transport, SYMBOL_KEY).rows(API, ACNT_YR="2024")
    assert _query(transport.urls[0])["Key"] == [SYMBOL_KEY]
    assert "Key=ab%2Bcd%2Fef%3Dgh" in transport.urls[0]


@pytest.mark.parametrize("api_name", list(APIS))
def test_every_api_in_the_table_is_called_by_its_name(api_name: str) -> None:
    transport = FakeTransport([_json(_page([], 0, api=api_name))])
    _client(transport).rows(api_name, **ARGS[api_name])
    path = urllib.parse.urlsplit(transport.urls[0]).path
    assert path == f"/{api_name}"
    assert APIS[api_name].title


def test_every_search_argument_is_sent() -> None:
    api = openfiscal.SPENDING_OF_PROGRAMS
    transport = FakeTransport([_json(_page([], 0, api=api))])
    _client(transport).rows(api, FSCL_YY="2024", EXE_M="01", OFFC_CD="069", FSCL_CD="110")
    query = _query(transport.urls[0])
    assert query["FSCL_YY"] == ["2024"]
    assert query["EXE_M"] == ["01"]
    assert query["OFFC_CD"] == ["069"]
    assert query["FSCL_CD"] == ["110"]


def test_paging_stops_after_a_full_last_page() -> None:
    first = [{"ACNT_YR": "2024", "RN": str(number)} for number in range(ROWS_PER_REQUEST)]
    second = [
        {"ACNT_YR": "2024", "RN": str(number)}
        for number in range(ROWS_PER_REQUEST, 2 * ROWS_PER_REQUEST)
    ]
    total = 2 * ROWS_PER_REQUEST
    transport = FakeTransport([_json(_page(first, total)), _json(_page(second, total))])
    rows = _client(transport).rows(API, ACNT_YR="2024")
    assert len(rows) == total
    assert [_query(url)["pIndex"] for url in transport.urls] == [["1"], ["2"]]


def test_a_partial_last_page_ends_paging() -> None:
    first = [{"ACNT_YR": "2024", "RN": str(number)} for number in range(ROWS_PER_REQUEST)]
    last = [{"ACNT_YR": "2024", "RN": str(number)} for number in range(ROWS_PER_REQUEST, 1500)]
    transport = FakeTransport([_json(_page(first, 1500)), _json(_page(last, 1500))])
    rows = _client(transport).rows(API, ACNT_YR="2024")
    assert len(rows) == 1500
    assert len(transport.urls) == 2
    assert _query(transport.urls[1])["pIndex"] == ["2"]


def test_a_short_page_ends_paging_when_the_total_is_missing() -> None:
    transport = FakeTransport([_json(_page([_row(), _row()], None))])
    rows = _client(transport).rows(API, ACNT_YR="2024")
    assert len(rows) == 2
    assert len(transport.urls) == 1


def test_pages_over_the_limit_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openfiscal, "ROWS_PER_REQUEST", 10)
    monkeypatch.setattr(collect_client, "MAX_PAGES", 2)
    transport = FakeTransport([_json(_page([_row()] * 10, 25))])
    with pytest.raises(TooManyPagesError):
        _client(transport).rows(API, ACNT_YR="2024")
    assert len(transport.urls) == 1


def test_fewer_rows_than_the_total_raise() -> None:
    transport = FakeTransport([_json(_page([_row()], 3))])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "invalid-response"


def test_a_body_wrapped_in_a_json_string_is_read() -> None:
    wrapped = json.dumps(json.dumps(_page([_row()], 1), ensure_ascii=False))
    transport = FakeTransport([(200, wrapped.encode("utf-8"))])
    assert _client(transport).rows(API, ACNT_YR="2024") == [_row()]


def test_created_status_is_a_normal_answer() -> None:
    transport = FakeTransport([_json(_page([_row()], 1), status=201)])
    assert _client(transport).rows(API, ACNT_YR="2024") == [_row()]


def test_no_data_code_returns_an_empty_list() -> None:
    payload = _page([], 0, code="INFO-200", message=NO_DATA_MESSAGE)
    transport = FakeTransport([_json(payload)])
    assert _client(transport).rows(API, ACNT_YR="2024") == []


def test_a_top_level_no_data_result_returns_an_empty_list() -> None:
    payload = {"RESULT": {"CODE": "INFO-200", "MESSAGE": NO_DATA_MESSAGE}}
    transport = FakeTransport([_json(payload)])
    assert _client(transport).rows(API, ACNT_YR="2024") == []


def test_an_error_code_in_the_head_raises() -> None:
    payload = _page([], 0, code="ERROR-300", message="필수 값이 누락되어 있습니다.")
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "ERROR-300"
    assert info.value.service == SERVICE
    assert "필수 값" in info.value.message


def test_an_error_code_at_the_top_level_raises() -> None:
    payload = {"RESULT": {"CODE": "ERROR-290", "MESSAGE": "인증키가 유효하지 않습니다."}}
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "ERROR-290"
    assert info.value.status == 200


def test_the_daily_limit_code_raises_limit_exceeded() -> None:
    payload = _page([], 0, code="ERROR-337", message="일별 트래픽 제한을 넘은 호출입니다.")
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiLimitExceeded) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "ERROR-337"


def test_an_http_error_uses_the_body_code() -> None:
    payload = {"RESULT": {"CODE": "ERROR-500", "MESSAGE": "서버 오류입니다."}}
    transport = FakeTransport([_json(payload, status=500)])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "ERROR-500"
    assert info.value.status == 500


def test_an_http_error_without_a_body_code_uses_the_status() -> None:
    transport = FakeTransport([(502, b"<html>bad gateway</html>")])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "502"
    assert info.value.status == 502


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        json.dumps({"OTHER": []}).encode(),
        json.dumps(_page(["not a row"], 1)).encode(),
        json.dumps({API: []}).encode(),
    ],
)
def test_a_malformed_answer_raises(body: bytes) -> None:
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "invalid-response"


def test_a_null_body_raises() -> None:
    transport = FakeTransport([(200, b"null")])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert info.value.code == "invalid-response"


def test_the_key_is_masked_in_rows() -> None:
    note = f"주소 {BASE_URL}/{API}?Key={SYMBOL_KEY} 원문 {SYMBOL_KEY} 인코딩 {ENCODED_KEY}"
    row = {**_row(), "NOTE": note}
    transport = FakeTransport([_json(_page([row], 1))])
    rows = _client(transport, SYMBOL_KEY).rows(API, ACNT_YR="2024")
    text = json.dumps(rows, ensure_ascii=False)
    assert SYMBOL_KEY not in text
    assert ENCODED_KEY not in text
    assert MASK in text
    assert rows[0]["SUM_NASS_TREV_BDG_AMT"] == "1,000"


def test_the_key_is_masked_in_error_messages() -> None:
    note = f"다시 보내세요: {BASE_URL}/{API}?Key={TEST_KEY}"
    transport = FakeTransport([_json(_page([], 0, code="ERROR-300", message=note))])
    with pytest.raises(ApiError) as info:
        _client(transport).rows(API, ACNT_YR="2024")
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in info.value.message
    assert MASK in info.value.message


def test_the_encoded_key_is_masked_in_error_messages() -> None:
    note = f"다시 보내세요: {BASE_URL}/{API}?Key={ENCODED_KEY}"
    payload = {"RESULT": {"CODE": "ERROR-290", "MESSAGE": note}}
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiError) as info:
        _client(transport, SYMBOL_KEY).rows(API, ACNT_YR="2024")
    assert ENCODED_KEY not in str(info.value)
    assert SYMBOL_KEY not in str(info.value)
    assert MASK in info.value.message


def test_a_connection_error_masks_the_key() -> None:
    def fail(url: str) -> Exception:
        return ApiConnectionError(f"연결하지 못했습니다: {url}")

    client = OpenFiscalClient(TEST_KEY, transport=RaisingTransport(fail), limiter=RateLimiter(0.0))
    with pytest.raises(ApiConnectionError) as info:
        client.rows(API, ACNT_YR="2024")
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in repr(info.value)


def test_client_keeps_the_key_out_of_repr_and_str() -> None:
    client = OpenFiscalClient(TEST_KEY)
    assert TEST_KEY not in repr(client)
    assert TEST_KEY not in str(client)


def test_client_reads_the_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, TEST_KEY)
    transport = FakeTransport([_json(_page([_row()], 1))])
    OpenFiscalClient(transport=transport, limiter=RateLimiter(0.0)).rows(API, ACNT_YR="2024")
    assert _query(transport.urls[0])["Key"] == [TEST_KEY]


def test_client_without_a_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    with pytest.raises(MissingApiKeyError):
        OpenFiscalClient()


@pytest.mark.parametrize("api_name", ["", "OPFI999", " opfi156 "])
def test_an_unknown_api_name_is_refused(api_name: str) -> None:
    with pytest.raises(ValueError):
        _client(FakeTransport([])).rows(api_name, ACNT_YR="2024")


def test_an_argument_the_api_does_not_take_is_refused() -> None:
    with pytest.raises(ValueError):
        _client(FakeTransport([])).rows(API, WRONG="1")


def test_a_missing_required_argument_is_refused() -> None:
    client = _client(FakeTransport([]))
    with pytest.raises(ValueError):
        client.rows(openfiscal.SPENDING_OF_PROGRAMS, FSCL_YY="2024")


@pytest.mark.parametrize("value", ["", "   ", 2024])
def test_a_blank_or_non_string_argument_is_refused(value: object) -> None:
    client = _client(FakeTransport([]))
    with pytest.raises(ValueError):
        client.rows(API, ACNT_YR=value)  # type: ignore[arg-type]


def test_arguments_are_stripped_before_they_are_sent() -> None:
    transport = FakeTransport([_json(_page([_row()], 1))])
    _client(transport).rows(API, ACNT_YR=" 2024 ")
    assert _query(transport.urls[0])["ACNT_YR"] == ["2024"]


def test_the_error_message_does_not_repeat_the_sent_value() -> None:
    secret = "비밀-값-1234"
    client = _client(FakeTransport([]))
    with pytest.raises(ValueError) as info:
        client.rows(API, WRONG=secret)
    assert secret not in str(info.value)


def test_collect_openfiscal_writes_the_csv_file(tmp_path: Path) -> None:
    transport = FakeTransport([_json(_page([_row()], 1))])
    path = collect_openfiscal(
        tmp_path / "out",
        API,
        ACNT_YR="2024",
        api_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path.name == f"openfiscal_{API}.csv"
    assert path.is_file()
    text = path.read_text(encoding="utf-8-sig")
    assert "1,000" in text
    assert TEST_KEY not in text


@pytest.mark.parametrize(
    ("dataset", "names"),
    [
        ("openfiscal_budget_by_program", ["fscl_yy"]),
        ("openfiscal_spending_of_programs", ["fscl_yy", "offc_cd"]),
    ],
)
def test_the_dataset_takes_only_the_arguments_that_form_its_group(
    dataset: str, names: list[str]
) -> None:
    # 좁히는 조건으로 다시 받으면 그 해의 다른 행이 지워지므로 묶음을 이루는 조건만 받는다.
    assert [item.name for item in CATALOG[dataset].conditions] == names
