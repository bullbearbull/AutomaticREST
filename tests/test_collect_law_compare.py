"""신구법 비교 프리셋 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_compare import CompareClient, collect_law_changes

KEY = "compare-oc-secret-123"
MST = 122682


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _info(number: int, name: str) -> dict[str, Any]:
    return {
        "법령일련번호": number,
        "법령ID": number + 1000,
        "시행일자": "20260101",
        "공포일자": "20251201",
        "공포번호": "제2025-1호",
        "현행여부": "Y",
        "제개정구분명": "일부개정",
        "법령명": name,
        "법종구분": "법률",
    }


def _payload(**changes: object) -> dict[str, Any]:
    compare: dict[str, Any] = {
        "신구법존재여부": "Y",
        "구조문_기본정보": _info(1, "가나다법"),
        "신조문_기본정보": _info(2, "가나다법"),
        "구조문목록": {"조문": ["구 제1조", "구 제2조"]},
        "신조문목록": {"조문": ["신 제1조", "신 제2조"]},
    }
    compare.update(changes)
    return {"아무거나": {"비교": compare}}


def _client(transport: FakeTransport) -> CompareClient:
    return CompareClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_positional_pairs_keep_the_longer_side_and_source() -> None:
    transport = FakeTransport(
        _json(_payload(신조문목록={"조문": ["신 제1조", "신 제2조", "신 제3조"]}))
    )
    rows = _client(transport).changes(MST)

    assert [row["구조문"] for row in rows] == ["구 제1조", "구 제2조", ""]
    assert [row["신조문"] for row in rows] == ["신 제1조", "신 제2조", "신 제3조"]
    assert [row["순서"] for row in rows] == [1, 2, 3]
    assert all(row["출처"] == "법제처 국가법령정보센터" for row in rows)
    assert _query(transport.urls[0]) == {
        "OC": [KEY],
        "target": ["oldAndNew"],
        "MST": [str(MST)],
        "type": ["JSON"],
    }


def test_numbered_articles_pair_by_number_and_keep_new_only_article() -> None:
    old = [
        {"no": "1", "content": "구 제1조"},
        {"no": "2", "content": "구 제2조"},
    ]
    new = [
        {"no": "2", "content": "신 제2조"},
        {"no": "1", "content": "신 제1조"},
        {"no": "3", "content": "신 제3조"},
    ]
    rows = _client(
        FakeTransport(_json(_payload(구조문목록={"조문": old}, 신조문목록={"조문": new})))
    ).changes(MST)

    assert [(row["구조문"], row["신조문"]) for row in rows] == [
        ("구 제1조", "신 제1조"),
        ("구 제2조", "신 제2조"),
        ("", "신 제3조"),
    ]


def test_single_article_object_and_marks_are_kept() -> None:
    payload = _payload(
        구조문목록={"조문": {"no": "1", "content": "<P>구 <신설></P>"}},
        신조문목록={"조문": {"no": "1", "content": "<P>신 <전문개정></P>"}},
    )
    [row] = _client(FakeTransport(_json(payload))).changes(MST)

    assert row["구조문"] == "<P>구 <신설></P>"
    assert row["신조문"] == "<P>신 <전문개정></P>"


def test_n_flag_returns_no_rows() -> None:
    assert _client(FakeTransport(_json(_payload(신구법존재여부="N")))).changes(MST) == []


def test_unknown_fields_and_empty_cells_are_kept() -> None:
    old = _info(1, "가나다법")
    old["구비고"] = "구 메모"
    new = _info(2, "가나다법")
    new["신비고"] = None
    payload = _payload(구조문_기본정보=old, 신조문_기본정보=new, 비고="전체 메모")
    [row] = _client(FakeTransport(_json(payload))).changes(MST)[:1]

    assert row["구_구비고"] == "구 메모"
    assert row["신_신비고"] == ""
    assert row["비고"] == "전체 메모"
    assert row["법령ID"] == 1002
    assert row["제개정구분명"] == "일부개정"


def test_key_is_masked_in_rows_and_errors() -> None:
    payload = _payload(신조문목록={"조문": [f"신 제1조 {KEY}"]})
    rows = _client(FakeTransport(_json(payload))).changes(MST)
    assert KEY not in json.dumps(rows, ensure_ascii=False)

    transport = FakeTransport(_json({"result": "error", "msg": f"bad {KEY}"}))
    with pytest.raises(ApiError) as caught:
        _client(transport).changes(MST)
    assert KEY not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html></html>"),
        (200, b"{}"),
        (200, b"[]"),
    ],
)
def test_bad_answers_are_api_errors(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError):
        _client(FakeTransport(response)).changes(MST)


def test_collect_deduplicates_and_writes_csv(tmp_path: Path) -> None:
    transport = FakeTransport(_json(_payload()), _json(_payload()))
    path = collect_law_changes(
        tmp_path,
        [MST, str(MST), 2],
        oc=KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )

    assert path.name == "law_changes.csv"
    assert len(transport.urls) == 2
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 4
    assert rows[0]["출처"] == "법제처 국가법령정보센터"


@pytest.mark.parametrize("msts", [[], [0], [True], ["abc"], "1"])
def test_wrong_number_lists_stop_before_any_request(msts: object, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_law_changes(
            tmp_path,
            msts,  # type: ignore[arg-type]
            oc=KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
