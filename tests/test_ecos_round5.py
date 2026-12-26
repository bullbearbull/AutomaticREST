"""한국은행 ECOS 프리셋의 추가 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets import ecos
from automaticrest.collect.presets.ecos import EcosClient

TEST_KEY = "test-key-1234567890"


def _json(payload: Mapping[str, Any], status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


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


def _client(transport: FakeTransport) -> EcosClient:
    return EcosClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _row(time: str = "202401") -> dict[str, Any]:
    return {"STAT_CODE": "722Y001", "TIME": time, "DATA_VALUE": "1.5"}


def test_a_single_row_object_is_one_row() -> None:
    payload = {"StatisticSearch": {"list_total_count": 1, "row": _row()}}
    transport = FakeTransport([_json(payload)])
    rows = _client(transport).statistic_search("722Y001", "M", "202401", "202401")
    assert rows == [_row()]


def test_a_full_page_without_a_total_count_reads_the_next_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ecos, "ROWS_PER_REQUEST", 2)
    pages = [
        _json({"StatisticSearch": {"row": [_row("202401"), _row("202402")]}}),
        _json({"StatisticSearch": {"row": [_row("202403")]}}),
    ]
    transport = FakeTransport(pages)
    rows = _client(transport).statistic_search("722Y001", "M", "202401", "202403")
    assert [row["TIME"] for row in rows] == ["202401", "202402", "202403"]
    assert len(transport.urls) == 2


def test_a_result_list_with_no_data_is_an_empty_list() -> None:
    payload = {"RESULT": [{"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}]}
    transport = FakeTransport([_json(payload)])
    rows = _client(transport).statistic_search("722Y001", "M", "202401", "202401")
    assert rows == []


def test_a_result_list_keeps_the_error_code() -> None:
    payload = {"RESULT": [{"CODE": "ERROR-602", "MESSAGE": "과도한 호출"}]}
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiLimitExceeded) as info:
        _client(transport).statistic_search("722Y001", "M", "202401", "202401")
    assert info.value.code == "ERROR-602"


def test_a_result_list_keeps_the_code_on_an_http_error() -> None:
    payload = {"RESULT": [{"CODE": "ERROR-500", "MESSAGE": "서버 오류입니다."}]}
    transport = FakeTransport([_json(payload, status=500)])
    with pytest.raises(ApiError) as info:
        _client(transport).statistic_search("722Y001", "M", "202401", "202401")
    assert info.value.code == "ERROR-500"
    assert info.value.status == 500
