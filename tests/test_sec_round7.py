"""SEC 7차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.sec import BASE_URL, WWW_URL, SecClient

CONTACT = "someone.long+data@example.com"
CIK = "0000320193"
SUBMISSIONS = f"/submissions/CIK{CIK}.json"
NO_DATA = b"<?xml version='1.0'?><Error><Code>NoSuchKey</Code><Message>none</Message></Error>"
ACCESSION = "0001193125-14-383437"
XBRL_FOLDER = f"{WWW_URL}/Archives/edgar/data/320193/000119312514383437"
XBRL_INDEX = f"{XBRL_FOLDER}/index.json"
INSTANCE = "example-20140927.xml"
LABELS = "example-20140927_lab.xml"
SCHEMA = "example-20140927.xsd"


class _Server:
    """경로마다 정해 둔 응답을 돌려주는 전송. 없는 경로는 데이터가 없다는 404다."""

    def __init__(self, answers: Mapping[str, object]) -> None:
        self._answers = answers
        self.paths: list[str] = []

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        del timeout, headers
        path = url.removeprefix(BASE_URL)
        self.paths.append(path)
        if path not in self._answers:
            return 404, NO_DATA
        answer = self._answers[path]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return 200, body


def _client(server: _Server) -> SecClient:
    return SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0))


def _filings(*rows: tuple[str, str, str]) -> dict[str, list[str]]:
    names = ("accessionNumber", "filingDate", "form")
    return {name: [row[index] for row in rows] for index, name in enumerate(names)}


def _submissions(recent: object) -> dict[str, object]:
    return {"cik": CIK, "name": "Example Inc.", "filings": {"recent": recent, "files": []}}


def _numbers(rows: list[dict[str, Any]]) -> list[object]:
    return [row["accessionNumber"] for row in rows]


def test_one_form_given_as_text_is_kept_like_a_list() -> None:
    recent = _filings(("a-4", "2024-11-01", "10-K"), ("a-3", "2024-08-02", "10-Q"))
    server = _Server({SUBMISSIONS: _submissions(recent)})
    client = _client(server)
    assert _numbers(client.filings(CIK, forms="10-K")) == ["a-4"]
    assert client.filings(CIK, forms="10-K") == client.filings(CIK, forms=["10-K"])


def test_forms_that_are_neither_text_nor_a_list_are_refused() -> None:
    bad: Any = 10
    server = _Server({SUBMISSIONS: _submissions(_filings())})
    with pytest.raises(ValueError):
        _client(server).filings(CIK, forms=bad)
    assert server.paths == []


def _xbrl_index(*names: str) -> dict[str, object]:
    return {"directory": {"item": [{"name": name} for name in names]}}


@pytest.mark.parametrize("definition", [LABELS, SCHEMA])
def test_old_xbrl_uses_the_instance_that_matches_its_definition(definition: str) -> None:
    server = _Server(
        {
            XBRL_INDEX: _xbrl_index(INSTANCE, definition, "example-20140927_cal.xml"),
            f"{XBRL_FOLDER}/{INSTANCE}": b"values",
            f"{XBRL_FOLDER}/{definition}": b"definition",
        }
    )
    assert _client(server).xbrl_files(CIK, ACCESSION) == {
        INSTANCE: b"values",
        definition: b"definition",
    }
    assert server.paths == [
        XBRL_INDEX,
        f"{XBRL_FOLDER}/{INSTANCE}",
        f"{XBRL_FOLDER}/{definition}",
    ]


def test_old_xbrl_without_a_matching_instance_is_empty() -> None:
    server = _Server({XBRL_INDEX: _xbrl_index(LABELS, SCHEMA)})
    assert _client(server).xbrl_files(CIK, ACCESSION) == {}
    assert server.paths == [XBRL_INDEX]
