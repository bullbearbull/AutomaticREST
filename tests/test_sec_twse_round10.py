"""SEC·대만 거래소 10차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.sec import SecClient, cik_code
from automaticrest.collect.presets.twse import TwseClient

CONTACT = "made.up+round10@example.com"
CIK = "0001234567"


class _SecServer:
    """경로마다 정해 둔 응답을 돌려주는 전송."""

    def __init__(self, answers: Mapping[str, bytes]) -> None:
        self._answers = answers
        self.paths: list[str] = []

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        del timeout, headers
        path = url.split(".gov", 1)[-1]
        self.paths.append(path)
        return 200, self._answers[path]


def _sec(server: _SecServer) -> SecClient:
    return SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0))


@pytest.mark.parametrize("cik", ["0", "0000000000", " 00 "])
def test_a_cik_of_only_zeros_is_refused_before_a_request(cik: str) -> None:
    server = _SecServer({})
    with pytest.raises(ValueError):
        cik_code(cik)
    with pytest.raises(ValueError):
        _sec(server).company(cik)
    assert server.paths == []


def test_a_frame_row_with_a_zero_cik_is_an_error() -> None:
    path = "/api/xbrl/frames/us-gaap/Assets/USD/CY2024.json"
    payload = {
        "taxonomy": "us-gaap",
        "tag": "Assets",
        "label": "자산",
        "uom": "USD",
        "ccp": "CY2024",
        "data": [{"cik": 0, "val": 7}],
    }
    server = _SecServer({path: json.dumps(payload).encode()})
    with pytest.raises(ApiError):
        _sec(server).frame("us-gaap/Assets", "CY2024")


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_a_non_json_number_constant_in_facts_is_an_error(constant: bytes) -> None:
    path = f"/api/xbrl/companyfacts/CIK{CIK}.json"
    body = (
        b'{"cik": 1234567, "entityName": "Example", "facts": {"us-gaap": '
        b'{"Assets": {"label": "Assets", "units": {"USD": [{"val": ' + constant + b"}]}}}}}"
    )
    server = _SecServer({path: body})
    with pytest.raises(ApiError):
        _sec(server).facts(CIK)


def test_an_encoded_duplicate_speaker_time_is_still_filled_to_six_digits() -> None:
    rows: list[dict[str, Any]] = [{"發言時間": "70003", "&#30332;言時間": "80004"}]
    body = json.dumps(rows, ensure_ascii=False).encode()
    client = TwseClient(
        transport=lambda _url, _timeout: (200, body),
        limiter=RateLimiter(0.0),
    )
    assert client.announcements() == [{"發言時間": "070003", "&#30332;言時間": "080004"}]
