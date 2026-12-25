"""위원회 결정문 목록 프리셋 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_committee_lists import (
    _TABLES,
    CommitteeListClient,
    collect_committee_lists,
)

KEY = "committee-oc-secret-123"


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _page(rows: object, total: int, page: int = 1) -> dict[str, Any]:
    return {"감싼것": {"section": {"totalCnt": total, "page": page, "rows": rows}}}


def _row(target: str = "ppc", **changes: Any) -> dict[str, Any]:
    row = {name: f"{name} 값" for name in _TABLES[target][1]}
    row["결정문일련번호"] = "1"
    row.update(changes)
    return row


def _client(transport: FakeTransport) -> CommitteeListClient:
    return CommitteeListClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


@pytest.mark.parametrize("target", list(_TABLES))
def test_each_target_has_agency_fields_source_and_encoded_query(target: str) -> None:
    transport = FakeTransport(_json(_page(_row(target), 1)))
    rows = _client(transport).search(target, "가나 다")

    [row] = rows
    assert row["대상"] == target
    assert row["기관명"] == _TABLES[target][0]
    assert list(row)[: 2 + len(_TABLES[target][1])] == [
        "대상",
        "기관명",
        *_TABLES[target][1],
    ]
    assert row["출처"] == "법제처 국가법령정보센터"
    assert _query(transport.urls[0])["query"] == ["가나 다"]


def test_in_text_and_newest_first_parameters() -> None:
    transport = FakeTransport(_json(_page(_row(), 1)))
    _client(transport).search("ppc", "제1조", in_text=True, newest_first=True)

    query = _query(transport.urls[0])
    assert query["search"] == ["2"]
    assert query["sort"] == ["ddes"]


@pytest.mark.parametrize("target", ["fsc", "nhrck"])
def test_targets_without_date_order_reject_newest_first(target: str) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).search(target, newest_first=True)
    assert transport.urls == []


@pytest.mark.parametrize("query", ["", "   ", "한\n줄", "한\r줄"])
def test_bad_queries_stop_before_request(query: str) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).search("ppc", query)
    assert transport.urls == []


def test_bad_target_and_limit_stop_before_request() -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).search("other")
    with pytest.raises(ValueError):
        _client(transport).search("ppc", max_rows=0)
    assert transport.urls == []


def test_paging_deduplicates_only_identical_rows() -> None:
    first = _row(결정문일련번호="1", 안건명="같은 결정")
    different = _row(결정문일련번호="1", 안건명="다른 결정")
    last = _row(결정문일련번호="2", 안건명="둘째 결정")
    transport = FakeTransport(
        _json(_page([first, different], 101)),
        _json(_page([first, last], 101, 2)),
    )

    rows = _client(transport).search("ppc")

    assert len(transport.urls) == 2
    assert [row["안건명"] for row in rows] == ["같은 결정", "다른 결정", "둘째 결정"]


def test_single_object_unknown_fields_and_null_cells_are_kept() -> None:
    raw = _row(안건명=None, 알수없음="남김")
    [row] = _client(FakeTransport(_json(_page(raw, 1)))).search("ppc")

    assert row["안건명"] == ""
    assert row["알수없음"] == "남김"


def test_zero_total_is_empty_and_positive_total_without_rows_is_error() -> None:
    assert _client(FakeTransport(_json(_page([], 0)))).search("ppc") == []
    with pytest.raises(ApiError):
        _client(FakeTransport(_json(_page([], 1)))).search("ppc")


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html></html>"),
        (200, b"{}"),
        _json({"result": "error", "msg": f"bad {KEY}"}),
    ],
)
def test_bad_answers_are_api_errors_and_mask_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport(response)).search("ppc")
    assert KEY not in str(caught.value)


def test_key_is_masked_in_detail_link_and_max_rows_is_applied() -> None:
    raw = _row(결정문상세링크=f"https://example.invalid/{KEY}")
    transport = FakeTransport(_json(_page([raw, _row(결정문일련번호="2")], 2)))
    rows = _client(transport).search("ppc", max_rows=1)

    assert len(rows) == 1
    assert KEY not in json.dumps(rows, ensure_ascii=False)


def test_collect_writes_target_filename(tmp_path: Path) -> None:
    path = collect_committee_lists(
        tmp_path,
        "nlrc",
        oc=KEY,
        transport=FakeTransport(_json(_page(_row("nlrc"), 1))),
        limiter=RateLimiter(0.0),
    )

    assert path.name == "nlrc_list.csv"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["기관명"] == "노동위원회"
