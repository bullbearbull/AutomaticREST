"""미국 SEC 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import (
    USER_AGENT,
    ApiError,
    ApiLimitExceeded,
    MissingApiKeyError,
    RateLimiter,
)
from automaticrest.collect.presets.sec import (
    BASE_URL,
    CONTACT_ENV_VAR,
    INVALID_RESPONSE,
    SERVICE,
    WWW_URL,
    SecClient,
    cik_code,
    collect_sec,
)

CONTACT = "someone.long+data@example.com"
CIK = "0000320193"
SUBMISSIONS = f"/submissions/CIK{CIK}.json"
OLDER = [f"/submissions/CIK{CIK}-submissions-00{number}.json" for number in (1, 2)]
FACTS = f"/api/xbrl/companyfacts/CIK{CIK}.json"
ASSETS = f"/api/xbrl/companyconcept/CIK{CIK}/us-gaap/Assets.json"
TICKERS = f"{WWW_URL}/files/company_tickers_exchange.json"
NO_DATA = b"<?xml version='1.0'?><Error><Code>NoSuchKey</Code><Message>none</Message></Error>"


class _Server:
    """경로마다 정해 둔 응답을 돌려주는 전송. 없는 경로는 데이터가 없다는 404다."""

    def __init__(self, answers: Mapping[str, object], status: int = 200) -> None:
        self._answers = answers
        self._status = status
        self.paths: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        assert url.startswith((BASE_URL, WWW_URL))
        path = url.removeprefix(BASE_URL)
        self.paths.append(path)
        self.headers.append(dict(headers))
        if path not in self._answers:
            return 404, NO_DATA
        answer = self._answers[path]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return self._status, body


def _client(server: _Server) -> SecClient:
    return SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0))


def _filings(*rows: tuple[str, str, str]) -> dict[str, list[str]]:
    """(접수번호, 제출한 날, 서식)을 응답처럼 칸마다의 목록으로 바꾼다."""
    names = ("accessionNumber", "filingDate", "form")
    return {name: [row[index] for row in rows] for index, name in enumerate(names)}


def _company(recent: object, *files: tuple[str, str, str]) -> dict[str, Any]:
    names = ("name", "filingFrom", "filingTo")
    listed = [
        dict(zip(names, (path.rsplit("/", 1)[1], *days), strict=True)) for path, *days in files
    ]
    return {
        "cik": CIK,
        "name": "Example Inc.",
        "tickers": ["EXA", "EXB"],
        "exchanges": ["Nasdaq", None],
        "addresses": {"mailing": {"city": "CUPERTINO", "zipCode": "95014"}},
        "formerNames": [{"name": "OLD EXAMPLE", "from": "1994-01-26"}],
        "phone": None,
        "filings": {"recent": recent, "files": listed},
    }


#: 최근 공시 둘과, 오래된 공시를 담은 파일 둘이 있는 회사.
HISTORY: dict[str, object] = {
    SUBMISSIONS: _company(
        _filings(("a-4", "2024-11-01", "10-K"), ("a-3", "2024-08-02", "10-Q")),
        (OLDER[0], "2010-01-01", "2014-01-31"),
        (OLDER[1], "1994-01-26", "2009-12-31"),
    ),
    OLDER[0]: _filings(("a-2", "2014-01-28", "10-Q")),
    OLDER[1]: _filings(("a-1", "1994-01-26", "10-K")),
}


def _numbers(rows: list[dict[str, Any]]) -> list[object]:
    return [row["accessionNumber"] for row in rows]


def test_the_contact_is_sent_in_the_user_agent() -> None:
    server = _Server({})
    _client(server).company(CIK)
    assert server.headers == [{"User-Agent": f"{USER_AGENT} {CONTACT}"}]
    assert CONTACT not in server.paths[0]


def test_the_contact_can_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CONTACT_ENV_VAR, raising=False)
    with pytest.raises(MissingApiKeyError, match=f"연락처가 없습니다.*{CONTACT_ENV_VAR}"):
        SecClient()
    monkeypatch.setenv(CONTACT_ENV_VAR, CONTACT)
    server = _Server({})
    client = SecClient(transport=server, limiter=RateLimiter(0.0))
    client.company(CIK)
    assert server.headers[0]["User-Agent"].endswith(f" {CONTACT}")
    assert repr(client) == "SecClient()"


@pytest.mark.parametrize(
    "contact",
    ["someone", "someone@example", "@example.org", "a b@example.com", "가@example.com", "a@@b.com"],
)
def test_a_contact_that_is_not_an_email_is_refused_without_showing_it(contact: str) -> None:
    with pytest.raises(ValueError, match="이메일") as info:
        SecClient(contact)
    assert contact not in str(info.value)


def _tickers(*rows: list[object]) -> dict[str, object]:
    return {"fields": ["cik", "name", "ticker", "exchange"], "data": list(rows)}


def test_every_ticker_is_a_row() -> None:
    payload = _tickers(
        [320193, "Example Inc.", "EXA", "Nasdaq"],
        [320193, "Example Inc.", "EXB", "OTC"],
        [1, f"about {CONTACT}", "ONE", None],
    )
    server = _Server({TICKERS: payload})
    assert _client(server).tickers() == [
        {"cik": CIK, "name": "Example Inc.", "ticker": "EXA", "exchange": "Nasdaq"},
        {"cik": CIK, "name": "Example Inc.", "ticker": "EXB", "exchange": "OTC"},
        {"cik": "0000000001", "name": "about ****", "ticker": "ONE", "exchange": None},
    ]
    assert server.paths == [TICKERS]
    assert server.headers == [{"User-Agent": f"{USER_AGENT} {CONTACT}"}]


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {TICKERS: {"0": {"cik_str": 320193, "ticker": "EXA", "title": "Example Inc."}}},
        {TICKERS: {"fields": ["name"], "data": [["Example Inc."]]}},
        {TICKERS: _tickers([320193, "Example Inc.", "EXA"])},
        {TICKERS: _tickers([None, "Example Inc.", "EXA", "Nasdaq"])},
    ],
    ids=["missing", "other-file", "no-cik", "short-row", "empty-cik"],
)
def test_a_list_of_another_shape_is_an_error(answers: dict[str, object]) -> None:
    with pytest.raises(ApiError) as info:
        _client(_Server(answers)).tickers()
    assert info.value.code == INVALID_RESPONSE


def test_a_company_becomes_one_row() -> None:
    row = _client(_Server(HISTORY)).company("320193")
    assert row == {
        "cik": CIK,
        "name": "Example Inc.",
        "tickers": "EXA; EXB",
        "exchanges": "Nasdaq; ",
        "addresses_mailing_city": "CUPERTINO",
        "addresses_mailing_zipCode": "95014",
        "formerNames": '[{"name": "OLD EXAMPLE", "from": "1994-01-26"}]',
        "phone": None,
    }


def test_older_filings_are_read_from_their_files() -> None:
    server = _Server(HISTORY)
    rows = _client(server).filings("320193")
    assert _numbers(rows) == ["a-4", "a-3", "a-2", "a-1"]
    assert {row["cik"] for row in rows} == {CIK}
    assert server.paths == [SUBMISSIONS, *OLDER]


@pytest.mark.parametrize(
    ("given", "numbers", "files"),
    [
        ({"start": "2014-01-28"}, ["a-4", "a-3", "a-2"], OLDER[:1]),
        ({"start": "2014-02-01"}, ["a-4", "a-3"], []),
        ({"end": "2009-12-31"}, ["a-1"], OLDER[1:]),
        ({"start": "2024-08-02", "end": "2024-08-02"}, ["a-3"], []),
        ({"forms": ["10-K"]}, ["a-4", "a-1"], OLDER),
        ({"forms": ["10-K", "10-Q"], "start": "2024-01-01"}, ["a-4", "a-3"], []),
        ({"forms": ["8-K"]}, [], OLDER),
    ],
)
def test_only_the_wanted_filings_and_files(
    given: dict[str, Any], numbers: list[str], files: list[str]
) -> None:
    server = _Server(HISTORY)
    assert _numbers(_client(server).filings(CIK, **given)) == numbers
    assert server.paths == [SUBMISSIONS, *files]


def test_a_missing_older_file_is_not_passed_over() -> None:
    answers = {path: answer for path, answer in HISTORY.items() if path != OLDER[1]}
    with pytest.raises(ApiError, match="목록에 있는 파일이 없습니다"):
        _client(_Server(answers)).filings(CIK)


@pytest.mark.parametrize("name", ["../../secret.json", "https://example.com/a.json", ""])
def test_a_file_name_of_another_shape_is_not_requested(name: str) -> None:
    file = {"name": name, "filingFrom": "1994-01-26", "filingTo": "2009-12-31"}
    company = {"cik": CIK, "filings": {"recent": _filings(), "files": [file]}}
    server = _Server({SUBMISSIONS: company})
    with pytest.raises(ApiError) as info:
        _client(server).filings(CIK)
    assert info.value.code == INVALID_RESPONSE
    assert server.paths == [SUBMISSIONS]


def test_columns_of_different_lengths_are_refused() -> None:
    recent = {**_filings(("a-1", "2024-11-01", "10-K")), "size": [1, 2]}
    with pytest.raises(ApiError, match="값의 수가 다릅니다"):
        _client(_Server({SUBMISSIONS: _company(recent)})).filings(CIK)


#: 단위 둘과 항목 둘이 있는 회사의 값. 실수는 받은 글자 그대로 와야 한다.
ALL_FACTS = b"""{"cik": 320193, "entityName": "Example Inc.", "facts": {
  "dei": {"EntityPublicFloat": {"label": null, "description": "long", "units": {
    "USD": [{"end": "2024-03-29", "val": 2628553000000, "accn": "a-4", "form": "10-K"}]}}},
  "us-gaap": {"EarningsPerShareBasic": {"label": "EPS", "description": "long", "units": {
    "USD/shares": [
      {"start": "2023-10-01", "end": "2024-09-28", "val": 0.00001, "accn": "a-4"},
      {"start": "2023-10-01", "end": "2024-09-28", "val": 6.10, "accn": "a-5",
       "frame": "CY2024"}]}}}}}"""


def test_every_fact_of_a_company_is_a_row() -> None:
    server = _Server({FACTS: ALL_FACTS})
    rows = _client(server).facts("320193")
    assert [(row["taxonomy"], row["tag"], row["unit"], row["val"]) for row in rows] == [
        ("dei", "EntityPublicFloat", "USD", 2628553000000),
        ("us-gaap", "EarningsPerShareBasic", "USD/shares", "0.00001"),
        ("us-gaap", "EarningsPerShareBasic", "USD/shares", "6.10"),
    ]
    assert rows[2] == {
        "cik": CIK,
        "entityName": "Example Inc.",
        "taxonomy": "us-gaap",
        "tag": "EarningsPerShareBasic",
        "label": "EPS",
        "unit": "USD/shares",
        "start": "2023-10-01",
        "end": "2024-09-28",
        "val": "6.10",
        "accn": "a-5",
        "frame": "CY2024",
    }
    assert server.paths == [FACTS]


def test_one_concept_has_the_same_rows_as_all_facts() -> None:
    values = {"USD": [{"end": "2024-09-28", "val": 364980000000, "accn": "a-4"}]}
    body = {"label": "Assets", "description": "long", "units": values}
    head = {"cik": 320193, "entityName": "Example Inc."}
    server = _Server(
        {
            FACTS: {**head, "facts": {"us-gaap": {"Assets": body}}},
            ASSETS: {**head, "taxonomy": "us-gaap", "tag": "Assets", **body},
        }
    )
    client = _client(server)
    assert client.facts(CIK, "us-gaap/Assets") == client.facts(CIK)
    assert server.paths == [ASSETS, FACTS]


def test_a_frame_has_one_row_for_each_company() -> None:
    path = "/api/xbrl/frames/us-gaap/EarningsPerShareBasic/USD-per-shares/CY2024.json"
    payload = {
        "taxonomy": "us-gaap",
        "tag": "EarningsPerShareBasic",
        "ccp": "CY2024",
        "uom": "USD/shares",
        "label": "EPS",
        "pts": 1,
        "data": [{"accn": "a-4", "cik": 320193, "entityName": "Example Inc.", "val": 1}],
    }
    server = _Server({path: payload})
    rows = _client(server).frame("us-gaap/EarningsPerShareBasic", "CY2024", "USD/shares")
    assert rows == [
        {
            "taxonomy": "us-gaap",
            "tag": "EarningsPerShareBasic",
            "label": "EPS",
            "unit": "USD/shares",
            "frame": "CY2024",
            "accn": "a-4",
            "cik": CIK,
            "entityName": "Example Inc.",
            "val": 1,
        }
    ]


def test_no_data_is_an_empty_result() -> None:
    client = _client(_Server({}))
    assert client.company("1") == {}
    assert client.filings("1") == []
    assert client.facts("1") == []
    assert client.facts("1", "us-gaap/Assets") == []
    assert client.frame("us-gaap/Assets", "CY1900Q1I") == []


@pytest.mark.parametrize(
    ("status", "kind", "text"),
    [
        (403, ApiError, "연락처가 맞는지"),
        (429, ApiLimitExceeded, "10분 뒤에"),
        (404, ApiError, "해석하지 못했습니다"),
        (500, ApiError, "해석하지 못했습니다"),
    ],
)
def test_an_error_page_is_not_repeated(status: int, kind: type[ApiError], text: str) -> None:
    page = f"<html>{CONTACT} Undeclared Automated Tool</html>".encode()
    with pytest.raises(ApiError) as info:
        _client(_Server({FACTS: page}, status)).facts(CIK)
    assert type(info.value) is kind
    assert (info.value.service, info.value.status, info.value.code) == (
        SERVICE,
        status,
        str(status),
    )
    shown = "".join(traceback.format_exception(info.type, info.value, info.tb))
    assert text in shown
    assert "Undeclared" not in shown
    assert CONTACT not in shown


@pytest.mark.parametrize(
    "body",
    [
        b"<html></html>",
        b"[]",
        b"{}",
        b'{"facts": []}',
        b'{"facts": {"a": {"b": {"units": {"c": 1}}}}}',
    ],
)
def test_an_answer_of_another_shape_is_an_error(body: bytes) -> None:
    with pytest.raises(ApiError) as info:
        _client(_Server({FACTS: body})).facts(CIK)
    assert info.value.code == INVALID_RESPONSE


def test_the_contact_is_hidden_in_the_rows() -> None:
    answers = {SUBMISSIONS: {"cik": CIK, "name": f"about {CONTACT}"}}
    assert _client(_Server(answers)).company(CIK)["name"] == "about ****"


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.company(""),
        lambda client: client.company("12345678901"),
        lambda client: client.company("\uff11"),
        lambda client: client.filings(CIK, start="2024-1-1"),
        lambda client: client.filings(CIK, end="20240101"),
        lambda client: client.filings(CIK, start="2024-01-02", end="2024-01-01"),
        lambda client: client.filings(CIK, forms=[""]),
        lambda client: client.facts(CIK, "Assets"),
        lambda client: client.facts(CIK, "us-gaap/../Assets"),
        lambda client: client.frame("us-gaap/Assets", "CY2024Q5"),
        lambda client: client.frame("us-gaap/Assets", "CY2024I"),
        lambda client: client.frame("us-gaap/Assets", "CY2024", "USD/shares/x"),
    ],
)
def test_wrong_values_are_refused_before_a_request(call: Callable[[SecClient], object]) -> None:
    server = _Server({})
    with pytest.raises(ValueError):
        call(_client(server))
    assert server.paths == []


def test_a_cik_is_filled_to_ten_digits() -> None:
    assert [cik_code(value) for value in ("320193", " 0000320193 ", "1")] == [
        CIK,
        CIK,
        "0000000001",
    ]


def test_collect_sec_writes_three_files(tmp_path: Path) -> None:
    server = _Server({**HISTORY, FACTS: ALL_FACTS})
    paths = collect_sec(
        tmp_path,
        ["320193", CIK, "1"],
        contact=CONTACT,
        transport=server,
        limiter=RateLimiter(0.0),
    )
    assert [path.name for path in paths] == [
        "sec_companies.csv",
        "sec_filings.csv",
        "sec_facts.csv",
    ]
    counts = []
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as file:
            counts.append(len(list(csv.DictReader(file))))
    assert counts == [1, 4, 3]
    with pytest.raises(ValueError, match="비어 있습니다"):
        collect_sec(tmp_path, [], contact=CONTACT, transport=server)


ACCESSION = "0000320193-23-000106"
XBRL_FOLDER = f"{WWW_URL}/Archives/edgar/data/320193/000032019323000106"
XBRL_INDEX = f"{XBRL_FOLDER}/index.json"
XBRL_VALUES = "example-20230930_htm.xml"
XBRL_LABELS = "example-20230930_lab.xml"
XBRL_SCHEMA = "example-20230930.xsd"


def _xbrl_index(*names: str) -> dict[str, object]:
    return {"directory": {"item": [{"name": name} for name in names]}}


def test_xbrl_files_are_values_first_and_keep_the_original_bytes() -> None:
    values = b"<values>" + CONTACT.encode() + b"\x00"
    labels = b"<labels>" + CONTACT.encode() + b"\xff"
    server = _Server(
        {
            XBRL_INDEX: _xbrl_index(XBRL_VALUES, XBRL_LABELS),
            f"{XBRL_FOLDER}/{XBRL_VALUES}": values,
            f"{XBRL_FOLDER}/{XBRL_LABELS}": labels,
        }
    )
    found = _client(server).xbrl_files("320193", ACCESSION)
    assert list(found.items()) == [(XBRL_VALUES, values), (XBRL_LABELS, labels)]
    assert server.paths == [
        XBRL_INDEX,
        f"{XBRL_FOLDER}/{XBRL_VALUES}",
        f"{XBRL_FOLDER}/{XBRL_LABELS}",
    ]
    assert server.headers == [{"User-Agent": f"{USER_AGENT} {CONTACT}"}] * 3


def test_xbrl_files_use_the_schema_when_there_is_no_label_file() -> None:
    server = _Server(
        {
            XBRL_INDEX: _xbrl_index(XBRL_VALUES, XBRL_SCHEMA),
            f"{XBRL_FOLDER}/{XBRL_VALUES}": b"values",
            f"{XBRL_FOLDER}/{XBRL_SCHEMA}": b"schema",
        }
    )
    assert _client(server).xbrl_files(CIK, ACCESSION) == {
        XBRL_VALUES: b"values",
        XBRL_SCHEMA: b"schema",
    }
    assert server.paths == [
        XBRL_INDEX,
        f"{XBRL_FOLDER}/{XBRL_VALUES}",
        f"{XBRL_FOLDER}/{XBRL_SCHEMA}",
    ]


def test_a_filing_without_values_is_empty() -> None:
    server = _Server({XBRL_INDEX: _xbrl_index(XBRL_LABELS, XBRL_SCHEMA)})
    assert _client(server).xbrl_files(CIK, ACCESSION) == {}
    assert server.paths == [XBRL_INDEX]


@pytest.mark.parametrize("names", [[XBRL_VALUES, "other_htm.xml"], [XBRL_VALUES]])
def test_an_ambiguous_or_incomplete_xbrl_index_is_an_error(names: list[str]) -> None:
    server = _Server({XBRL_INDEX: _xbrl_index(*names)})
    with pytest.raises(ApiError):
        _client(server).xbrl_files(CIK, ACCESSION)
    assert server.paths == [XBRL_INDEX]


def test_a_named_file_that_is_missing_is_an_error() -> None:
    server = _Server({XBRL_INDEX: _xbrl_index(XBRL_VALUES, XBRL_LABELS)})
    with pytest.raises(ApiError, match="목록에 있는 파일이 없습니다"):
        _client(server).xbrl_files(CIK, ACCESSION)
    assert server.paths == [XBRL_INDEX, f"{XBRL_FOLDER}/{XBRL_VALUES}"]


def test_unsafe_names_in_the_index_are_skipped() -> None:
    server = _Server(
        {
            XBRL_INDEX: _xbrl_index(
                "../x_htm.xml",
                ".hidden_htm.xml",
                "한_htm.xml",
                "bad name_htm.xml",
                XBRL_VALUES,
                XBRL_LABELS,
            ),
            f"{XBRL_FOLDER}/{XBRL_VALUES}": b"values",
            f"{XBRL_FOLDER}/{XBRL_LABELS}": b"labels",
        }
    )
    assert _client(server).xbrl_files(CIK, ACCESSION) == {
        XBRL_VALUES: b"values",
        XBRL_LABELS: b"labels",
    }
    assert server.paths == [
        XBRL_INDEX,
        f"{XBRL_FOLDER}/{XBRL_VALUES}",
        f"{XBRL_FOLDER}/{XBRL_LABELS}",
    ]
    assert all(".." not in path for path in server.paths)


def test_amendments_are_opt_in_for_each_form() -> None:
    recent = _filings(
        ("a-4", "2024-11-01", "10-K"),
        ("a-5", "2024-10-01", "10-K/A"),
        ("a-3", "2024-08-02", "10-Q"),
        ("a-2", "2024-05-01", "10-Q/A"),
    )
    server = _Server({SUBMISSIONS: _company(recent)})
    client = _client(server)
    assert _numbers(client.filings(CIK, forms=["10-K"])) == ["a-4"]
    assert _numbers(client.filings(CIK, forms=["10-K"], amendments=True)) == ["a-4", "a-5"]
    assert _numbers(client.filings(CIK, forms=["10-Q"], amendments=True)) == ["a-3", "a-2"]


def test_a_wrong_accession_is_refused_before_a_request() -> None:
    server = _Server({})
    with pytest.raises(ValueError):
        _client(server).xbrl_files(CIK, "../000032019323000106")
    assert server.paths == []


def test_the_contact_is_hidden_in_xbrl_errors() -> None:
    page = f"<html>{CONTACT} Undeclared Automated Tool</html>".encode()
    with pytest.raises(ApiError) as info:
        _client(_Server({XBRL_INDEX: page}, status=403)).xbrl_files(CIK, ACCESSION)
    shown = "".join(traceback.format_exception(info.type, info.value, info.tb))
    assert CONTACT not in shown
    assert "Undeclared" not in shown
