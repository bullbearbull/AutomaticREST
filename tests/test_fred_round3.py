"""FRED 프리셋의 입력과 기존 칸 자리 확인 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.fred import (
    COUNT_KEY,
    OBSERVATIONS_KEY,
    SERIES_ID_COLUMN,
    SERIES_ID_PARAM,
    collect_fred,
)

#: 지어낸 키 — 영문 소문자·숫자 32자.
TEST_KEY = "z9y8x7w6v5u4t3s2r1q0p9o8n7m6l5k4"
SERIES = "QZTEST01"
OTHER_ID = "QZOLDER2"
QUESTION_ID = "QZQUESTION3"
ENCODING = "utf-8-sig"
ROW_REALTIME_START = "realtime_start"
ROW_REALTIME_END = "realtime_end"
ROW_DATE = "date"
ROW_VALUE = "value"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _observations(rows: list[dict[str, Any]], count: int = 1) -> tuple[int, bytes]:
    return _json({OBSERVATIONS_KEY: rows, COUNT_KEY: count})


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


def _observation_row(**fields: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        ROW_REALTIME_START: "2015-05-15",
        ROW_REALTIME_END: "2015-05-15",
        ROW_DATE: "2015-01-01",
        ROW_VALUE: "42.5",
    }
    row.update(fields)
    return row


def _collect(out_dir: Path, transport: FakeTransport, series_ids: Any) -> Path:
    return collect_fred(
        out_dir,
        series_ids,
        auth_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )


def _csv_rows(path: Path) -> list[list[str]]:
    with path.open(encoding=ENCODING, newline="") as stream:
        return list(csv.reader(stream))


@pytest.mark.parametrize("bad_ids", [None, 123, {SERIES: "note"}])
def test_series_ids_that_are_neither_a_string_nor_a_list_are_rejected(
    tmp_path: Path, bad_ids: object
) -> None:
    transport = FakeTransport([_observations([_observation_row()])])
    with pytest.raises(ValueError) as caught:
        _collect(tmp_path, transport, bad_ids)
    assert SERIES not in str(caught.value)
    assert transport.urls == []


def test_an_existing_series_id_column_keeps_its_place_in_the_csv(tmp_path: Path) -> None:
    row = _observation_row(**{SERIES_ID_COLUMN: OTHER_ID})
    transport = FakeTransport([_observations([row])])
    path = _collect(tmp_path, transport, SERIES)
    rows = _csv_rows(path)
    header = rows[0]
    assert header == [ROW_REALTIME_START, ROW_REALTIME_END, ROW_DATE, ROW_VALUE, SERIES_ID_COLUMN]
    assert header.count(SERIES_ID_COLUMN) == 1
    assert rows[1][header.index(SERIES_ID_COLUMN)] == SERIES
    assert rows[1][header.index(ROW_VALUE)] == "42.5"


def test_a_series_id_column_in_the_middle_keeps_its_place(tmp_path: Path) -> None:
    row = {
        ROW_REALTIME_START: "2015-05-15",
        SERIES_ID_COLUMN: OTHER_ID,
        ROW_REALTIME_END: "2015-05-15",
        ROW_DATE: "2015-01-01",
        ROW_VALUE: "42.5",
    }
    transport = FakeTransport([_observations([row])])
    path = _collect(tmp_path, transport, QUESTION_ID)
    rows = _csv_rows(path)
    header = rows[0]
    assert header == [
        ROW_REALTIME_START,
        SERIES_ID_COLUMN,
        ROW_REALTIME_END,
        ROW_DATE,
        ROW_VALUE,
    ]
    assert header.count(SERIES_ID_COLUMN) == 1
    assert rows[1][header.index(SERIES_ID_COLUMN)] == QUESTION_ID
    assert SERIES_ID_PARAM in transport.urls[0]
