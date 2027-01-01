"""공용 수집 틀의 9차 점검 — 앞에 UTF-8 BOM이 붙은 JSON 본문."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter, decode_json, decode_json_object
from automaticrest.collect.presets.ecos import EcosClient

#: UTF-8 BOM 바이트.
BOM = b"\xef\xbb\xbf"
KEY = "round9-ecos-key-1234"
STAT_CODE = "0000001"
ROW = {"STAT_CODE": STAT_CODE, "STAT_NAME": "가상지수", "TIME": "202401", "DATA_VALUE": "1.5"}


def _json_body(payload: Any) -> bytes:
    """UTF-8 JSON 본문을 만들고, 앞에 UTF-8 BOM을 붙인다."""
    return BOM + json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답만 돌려주고 받은 주소를 기록한다."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return 200, self._body


def test_decode_json_reads_an_object_with_a_utf8_bom() -> None:
    """앞에 UTF-8 BOM이 붙은 JSON 객체를 읽는다."""
    assert decode_json(_json_body({"a": 1})) == {"a": 1}


def test_decode_json_reads_a_list_with_a_utf8_bom() -> None:
    """앞에 UTF-8 BOM이 붙은 JSON 목록을 읽는다."""
    assert decode_json(_json_body([1, 2])) == [1, 2]


def test_decode_json_reads_spaces_after_a_utf8_bom() -> None:
    """BOM 바로 뒤에 빈칸이 있어도 JSON 객체를 읽는다."""
    assert decode_json(BOM + b'  {"a": 1}') == {"a": 1}


def test_decode_json_object_reads_an_object_with_a_utf8_bom() -> None:
    """객체만 돌려주는 해석기도 BOM이 붙은 객체를 읽는다."""
    assert decode_json_object(_json_body({"a": 1})) == {"a": 1}


def test_decode_json_returns_none_for_a_second_bom() -> None:
    """BOM이 두 번 붙은 본문은 한 번만 떼고, 여전히 JSON이 아니라 `None`이다."""
    assert decode_json(BOM + _json_body({"a": 1})) is None


def test_decode_json_returns_none_for_utf16_json() -> None:
    """UTF-16 JSON은 지금처럼 `None`이다(BOM을 떼어도 UTF-8만 읽는다)."""
    assert decode_json('{"a": 1}'.encode("utf-16")) is None


def test_ecos_client_reads_a_json_answer_with_a_utf8_bom() -> None:
    """ECOS 수집기가 BOM이 붙은 JSON 응답을 받아도 행을 읽는다."""
    body = _json_body({"StatisticSearch": {"list_total_count": 1, "row": [ROW]}})
    transport = FakeTransport(body)
    client = EcosClient(KEY, transport=transport, limiter=RateLimiter(0.0))

    rows = client.statistic_search(STAT_CODE, "M", "202401", "202401")

    assert rows == [ROW]
    assert urllib.parse.urlsplit(transport.urls[0]).path.split("/")[2] == "StatisticSearch"


@pytest.mark.parametrize("prefix", [b"", BOM])
@pytest.mark.parametrize("number", [b"NaN", b"Infinity", b"-Infinity", b"1e400"])
def test_ecos_rejects_nonfinite_number(prefix: bytes, number: bytes) -> None:
    body = (
        prefix
        + b'{"StatisticSearch":{"list_total_count":1,"row":[{"DATA_VALUE":'
        + number
        + b"}]}}"
    )
    client = EcosClient(KEY, transport=FakeTransport(body), limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as caught:
        client.statistic_search(STAT_CODE, "M", "202401", "202401")
    assert caught.value.code == "invalid-response"


def test_decode_json_preserves_finite_numbers_and_quoted_constants() -> None:
    assert decode_json(BOM + b'[1.5, -2e3, "NaN", "Infinity"]') == [1.5, -2000.0, "NaN", "Infinity"]
