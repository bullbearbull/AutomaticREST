"""SEC 9차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.sec import SecClient

CONTACT = "made.up+sec@example.com"
CIK = "0001234567"
SUBMISSIONS = f"/submissions/CIK{CIK}.json"
NO_DATA = b"<?xml version='1.0'?><Error><Code>NoSuchKey</Code></Error>"


class _Server:
    """경로마다 정해 둔 응답을 돌려주는 전송. 없는 경로는 데이터가 없다는 404다."""

    def __init__(self, answers: Mapping[str, object]) -> None:
        self._answers = answers
        self.paths: list[str] = []

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        del timeout, headers
        path = url.split(".gov", 1)[-1]
        self.paths.append(path)
        if path not in self._answers:
            return 404, NO_DATA
        answer = self._answers[path]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return 200, body


def _client(server: _Server) -> SecClient:
    return SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0))


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "30"])
def test_a_wrong_timeout_is_refused_before_a_request(timeout: Any) -> None:
    server = _Server({})
    with pytest.raises(ValueError) as caught:
        SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0), timeout=timeout)
    assert "30" not in str(caught.value)
    assert server.paths == []


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.filings(CIK, start="비밀날짜값"),
        lambda client: client.facts(CIK, "비밀항목값"),
        lambda client: client.frame("us-gaap/Assets", "CY2024", "비밀 단위!"),
        lambda client: client.frame("us-gaap/Assets", "비밀기간값"),
    ],
)
def test_error_messages_do_not_repeat_the_given_value(
    call: Callable[[SecClient], object],
) -> None:
    server = _Server({})
    with pytest.raises(ValueError) as caught:
        call(_client(server))
    assert "비밀" not in str(caught.value)
    assert server.paths == []


def test_a_missing_older_file_error_does_not_repeat_its_name() -> None:
    name = f"CIK{CIK}-submissions-001.json"
    payload = {
        "cik": CIK,
        "filings": {
            "recent": {"accessionNumber": [], "filingDate": [], "form": []},
            "files": [{"name": name, "filingFrom": "2001-01-01", "filingTo": "2002-01-01"}],
        },
    }
    with pytest.raises(ApiError) as caught:
        _client(_Server({SUBMISSIONS: payload})).filings(CIK)
    assert name not in str(caught.value)


def _frame(cik: object) -> dict[str, object]:
    return {
        "taxonomy": "us-gaap",
        "tag": "Assets",
        "label": "자산",
        "uom": "USD",
        "ccp": "CY2024",
        "data": [{"cik": cik, "val": 7}],
    }


@pytest.mark.parametrize("cik", ["", "abc", -5, 12345678901, "1.5"])
def test_a_frame_row_without_a_real_cik_is_an_error(cik: object) -> None:
    path = "/api/xbrl/frames/us-gaap/Assets/USD/CY2024.json"
    with pytest.raises(ApiError):
        _client(_Server({path: _frame(cik)})).frame("us-gaap/Assets", "CY2024")


def test_a_frame_cik_with_spaces_is_padded_like_a_given_cik() -> None:
    path = "/api/xbrl/frames/us-gaap/Assets/USD/CY2024.json"
    rows = _client(_Server({path: _frame(" 1234567 ")})).frame("us-gaap/Assets", "CY2024")
    assert rows[0]["cik"] == CIK
