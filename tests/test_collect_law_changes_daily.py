"""법령 변경·삭제 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect import client as collect_client
from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    RateLimiter,
    TooManyPagesError,
)
from automaticrest.collect.presets.law_changes_daily import (
    CHANGED_FIELDS,
    DELETED_FIELDS,
    KEY_ENV_VAR,
    KINDS,
    SOURCE,
    LawChangeClient,
    collect_law_changes_daily,
    plan_updates,
)

TEST_OC = "changes-oc-1234567890"
MASK = "****"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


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
    """URL이 들어간 예외를 내어 오류 가리기를 검증한다."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        raise RuntimeError(f"전송 실패 {url}")


def _client(transport: FakeTransport | RaisingTransport, oc: str = TEST_OC) -> LawChangeClient:
    return LawChangeClient(oc, transport=transport, limiter=RateLimiter(0.0))


def _changed_row(serial: int | str = 1, **extra: Any) -> dict[str, Any]:
    return {
        "법령일련번호": serial,
        "현행연혁코드": "H",
        "법령명한글": f"법령{serial}",
        "법령ID": f"ID{serial}",
        "공포일자": "20230101",
        "공포번호": "1",
        "제개정구분명": "제정",
        "소관부처코드": "001",
        "소관부처명": "부처",
        "법령구분명": "법률",
        "시행일자": "20230701",
        "자법타법여부": "자법",
        "법령상세링크": f"https://example.test/{serial}",
        **extra,
    }


def _deleted_row(serial: int | str = 1, kind: str = "법령", **extra: Any) -> dict[str, Any]:
    return {"일련번호": serial, "구분명": kind, "삭제일자": "20231016", **extra}


def _page(rows: object, total: int | str, page: int | str = 1, shape: int = 0) -> dict[str, Any]:
    if shape == 0:
        return {"lsHstInf": {"totalCnt": total, "page": page, "item": rows}}
    if shape == 1:
        return {"anything": {"deep": {"totalCnt": total, "page": page, "other": rows}}}
    return {"wrapper": [{"totalCnt": total, "page": page, "unexpectedName": rows}]}


def test_request_url_and_daily_range_are_inclusive() -> None:
    transport = FakeTransport(
        [
            _json(_page([_changed_row(1)], 1)),
            _json(_page([_changed_row(2)], 1)),
            _json(_page([_changed_row(3)], 1)),
        ]
    )
    rows = _client(transport).changed("20231230", "20240101")

    assert [_query(url)["regDt"][0] for url in transport.urls] == [
        "20231230",
        "20231231",
        "20240101",
    ]
    assert [row["변경일"] for row in rows] == ["20231230", "20231231", "20240101"]
    query = _query(transport.urls[0])
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["lsHstInf"]
    assert query["display"] == ["100"]
    assert query["page"] == ["1"]
    assert query["type"] == ["JSON"]
    assert {row["출처"] for row in rows} == {SOURCE}


def test_oc_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "env-changes-oc")
    transport = FakeTransport([_json(_page([], 0))])
    LawChangeClient(transport=transport, limiter=RateLimiter(0.0)).changed("20230101", "20230101")
    assert _query(transport.urls[0])["OC"] == ["env-changes-oc"]


def test_repr_masks_the_key() -> None:
    transport = FakeTransport([])
    assert TEST_OC not in repr(_client(transport))
    assert MASK in repr(_client(transport))


@pytest.mark.parametrize(
    ("day_from", "day_to"),
    [
        ("20230229", "20230301"),
        ("20230132", "20230201"),
        ("2023-01-01", "2023-01-02"),
        ("", "20230102"),
        ("20230103", "20230102"),
        ("20230101", "20240102"),
    ],
)
def test_bad_change_dates_stop_before_sending(day_from: str, day_to: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).changed(day_from, day_to)
    assert transport.urls == []


def test_366_change_days_are_allowed() -> None:
    transport = FakeTransport([_json(_page([], 0)) for _ in range(366)])
    assert _client(transport).changed("20230101", "20240101") == []
    assert len(transport.urls) == 366


@pytest.mark.parametrize(
    ("kind", "code"),
    [(None, None), *[(name, code) for name, code in KINDS.items()]],
)
def test_deleted_url_has_range_and_optional_kind(kind: str | None, code: str | None) -> None:
    transport = FakeTransport([_json(_page([_deleted_row()], 1))])
    rows = _client(transport).deleted("20231013", "20231016", kind)
    query = _query(transport.urls[0])
    assert query["target"] == ["delHst"]
    assert query["frmDt"] == ["20231013"]
    assert query["toDt"] == ["20231016"]
    assert query.get("knd") == (None if code is None else [code])
    assert rows[0]["출처"] == SOURCE


def test_wrong_deleted_kind_stops_before_sending() -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).deleted("20231013", "20231016", "알 수 없음")
    assert transport.urls == []


@pytest.mark.parametrize("shape", [0, 1, 2])
def test_rows_are_found_in_different_nested_shapes(shape: int) -> None:
    transport = FakeTransport([_json(_page([_changed_row(7)], 1, shape=shape))])
    row = _client(transport).changed("20230101", "20230101")[0]
    assert row["법령일련번호"] == 7
    assert row["법령명한글"] == "법령7"


def test_single_row_object_is_accepted() -> None:
    transport = FakeTransport([_json(_page(_changed_row(9), 1))])
    assert _client(transport).changed("20230101", "20230101")[0]["법령일련번호"] == 9


def test_rows_hidden_inside_list_wrappers_are_not_dropped() -> None:
    payload = {"outer": [{"wrapper": [_changed_row(1)]}, {"wrapper": [_changed_row(2)]}]}
    transport = FakeTransport([_json(payload)])
    rows = _client(transport).changed("20230101", "20230101")
    assert [row["법령일련번호"] for row in rows] == [1, 2]


def test_mixed_row_list_is_an_api_error() -> None:
    transport = FakeTransport([_json(_page([_changed_row(1), "unexpected"], 2))])
    with pytest.raises(ApiError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert caught.value.code == "invalid-response"


def test_missing_and_null_fields_become_empty_and_unknown_is_kept() -> None:
    row = _changed_row(1, 법령명한글=None, unknownField="  그대로  ", nullUnknown=None)
    transport = FakeTransport([_json(_page([row], 1))])
    changed = _client(transport).changed("20230101", "20230101")[0]
    assert changed["법령명한글"] == ""
    assert changed["unknownField"] == "  그대로  "
    assert changed["nullUnknown"] == ""
    for field in CHANGED_FIELDS:
        assert field in changed


def test_pagination_walks_all_pages() -> None:
    first = [_changed_row(number) for number in range(1, 101)]
    transport = FakeTransport(
        [_json(_page(first, 101, 1)), _json(_page([_changed_row(101)], 101, 2))]
    )
    rows = _client(transport).changed("20230101", "20230101")
    assert len(rows) == 101
    assert [_query(url)["page"][0] for url in transport.urls] == ["1", "2"]


def test_page_echo_mismatch_is_an_api_error() -> None:
    transport = FakeTransport([_json(_page([_changed_row()], 1, 2))])
    with pytest.raises(ApiError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert caught.value.code == "invalid-response"


def test_page_limit_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collect_client, "MAX_PAGES", 1)
    transport = FakeTransport(
        [_json(_page([_changed_row(number) for number in range(1, 101)], 101, 1))]
    )
    with pytest.raises(TooManyPagesError):
        _client(transport).changed("20230101", "20230101")


def test_total_zero_without_rows_is_empty() -> None:
    transport = FakeTransport([_json(_page([], 0))])
    assert _client(transport).changed("20230101", "20230101") == []


def test_positive_total_without_rows_is_an_api_error() -> None:
    transport = FakeTransport([_json(_page([], 2))])
    with pytest.raises(ApiError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert caught.value.code == "invalid-response"


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>not json</body></html>",
        b"not json",
        _json({"unknown": "field"})[1],
        _json([])[1],
    ],
)
def test_unreadable_or_fieldless_json_is_an_api_error(body: bytes) -> None:
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert caught.value.code == "invalid-response"


def test_wrong_key_response_is_masked() -> None:
    transport = FakeTransport(
        [_json({"result": "fail", "msg": f"bad key {TEST_OC} and {urllib.parse.quote(TEST_OC)}"})]
    )
    with pytest.raises(ApiError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert caught.value.code == "access-denied"
    assert TEST_OC not in str(caught.value)
    assert urllib.parse.quote(TEST_OC) not in str(caught.value)
    assert MASK in str(caught.value)


def test_transport_error_masks_the_key() -> None:
    transport = RaisingTransport()
    with pytest.raises(ApiConnectionError) as caught:
        _client(transport).changed("20230101", "20230101")
    assert TEST_OC not in str(caught.value)
    assert MASK in str(caught.value)


def test_key_inside_link_and_unknown_field_is_masked() -> None:
    row = _changed_row(1, 법령상세링크=f"https://example.test/{TEST_OC}", unknown=TEST_OC)
    transport = FakeTransport([_json(_page([row], 1))])
    changed = _client(transport).changed("20230101", "20230101")[0]
    assert changed["법령상세링크"] == f"https://example.test/{MASK}"
    assert changed["unknown"] == MASK
    assert TEST_OC not in json.dumps(changed, ensure_ascii=False)


def test_plan_updates_compares_numbers_and_deleted_wins() -> None:
    changed = [_changed_row("10"), _changed_row("2"), _changed_row("02"), _changed_row(3)]
    deleted = [
        _deleted_row("2", "법령"),
        _deleted_row(4, "행정규칙"),
        _deleted_row("5", "법령"),
    ]
    assert plan_updates(changed, deleted, [2, 4, 5, 10]) == {
        "fetch": [3],
        "again": [10],
        "remove": [2, 5],
    }


def test_collect_writes_both_files_with_rows(tmp_path: Path) -> None:
    transport = FakeTransport(
        [_json(_page([_changed_row(1)], 1)), _json(_page([_deleted_row(2)], 1))]
    )
    changed_path, deleted_path = collect_law_changes_daily(
        tmp_path,
        "20231013",
        "20231013",
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert changed_path == tmp_path / "law_changed.csv"
    assert deleted_path == tmp_path / "law_deleted.csv"
    with changed_path.open(encoding="utf-8-sig", newline="") as stream:
        changed = list(csv.DictReader(stream))
    with deleted_path.open(encoding="utf-8-sig", newline="") as stream:
        deleted = list(csv.DictReader(stream))
    assert changed[0]["변경일"] == "20231013"
    assert changed[0]["출처"] == SOURCE
    assert deleted[0]["일련번호"] == "2"
    assert deleted[0]["출처"] == SOURCE


def test_collect_writes_titles_when_nothing_happened(tmp_path: Path) -> None:
    transport = FakeTransport([_json(_page([], 0)), _json(_page([], 0))])
    changed_path, deleted_path = collect_law_changes_daily(
        tmp_path,
        "20231013",
        "20231013",
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    with changed_path.open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.reader(stream)) == ["변경일", *CHANGED_FIELDS, "출처"]
    with deleted_path.open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.reader(stream)) == [*DELETED_FIELDS, "출처"]


def test_collect_leaves_no_half_files_when_a_day_fails(tmp_path: Path) -> None:
    transport = FakeTransport(
        [_json(_page([_changed_row(1)], 1)), _json({"result": "fail", "msg": "bad"})]
    )
    with pytest.raises(ApiError):
        collect_law_changes_daily(
            tmp_path,
            "20231013",
            "20231014",
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert not (tmp_path / "law_changed.csv").exists()
    assert not (tmp_path / "law_deleted.csv").exists()


def test_collect_masks_the_key_in_files(tmp_path: Path) -> None:
    row = _changed_row(1, 법령상세링크=TEST_OC)
    transport = FakeTransport([_json(_page([row], 1)), _json(_page([_deleted_row(2)], 1))])
    changed_path, deleted_path = collect_law_changes_daily(
        tmp_path,
        "20231013",
        "20231013",
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert TEST_OC not in changed_path.read_text(encoding="utf-8-sig")
    assert TEST_OC not in deleted_path.read_text(encoding="utf-8-sig")
    assert MASK in changed_path.read_text(encoding="utf-8-sig")
