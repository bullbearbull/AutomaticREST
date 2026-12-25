"""헌법재판소 결정례 수집 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_detc import DetcClient, collect_detc, collect_detc_texts

KEY = "detc-oc-secret-123"


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 요청 주소를 모은다."""

    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode()


def _row(number: int = 1) -> dict[str, Any]:
    return {
        "헌재결정례일련번호": str(number),
        "사건명": f"사건 {number}",
        "헌재결정례상세링크": f"https://example.com/{KEY}",
    }


def _list_payload(rows: object, total: int = 1, page: int = 1) -> dict[str, Any]:
    return {
        "아무거나": {"section": {"target": "detc", "totalCnt": total, "page": page, "rows": rows}}
    }


def _decision(**changes: object) -> dict[str, Any]:
    return {
        "헌재결정례일련번호": "1",
        "종국일자": "20260101",
        "사건번호": "2020헌가1",
        "사건명": "가상 사건",
        "사건종류명": "위헌소원",
        "사건종류코드": "430101",
        "재판부구분코드": "430201",
        "판시사항": "판시",
        "결정요지": "요지",
        "전문": "전문",
        "참조조문": "헌법",
        "참조판례": "판례",
        "심판대상조문": "조문",
        "남는필드": "남는다",
        **changes,
    }


def _client(transport: FakeTransport) -> DetcClient:
    return DetcClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_search_walks_pages_and_sends_the_documented_parameters() -> None:
    transport = FakeTransport(
        _json(_list_payload(_row(1), 301, 1)),
        _json(_list_payload([_row(i) for i in range(2, 102)], 301, 2)),
        _json(_list_payload([_row(i) for i in range(102, 202)], 301, 3)),
        _json(_list_payload([_row(i) for i in range(202, 302)], 301, 4)),
    )
    rows = _client(transport).search(
        "가상", search_scope=1, decided_from="20260101", decided_to="20261231", max_rows=201
    )
    assert len(rows) == 201
    assert rows[-1]["사건명"] == "사건 201"
    assert [_query(url)["page"][0] for url in transport.urls] == ["1", "2", "3"]
    query = _query(transport.urls[0])
    assert query["target"] == ["detc"]
    assert query["query"] == ["가상"]
    assert query["search"] == ["1"]
    assert query["edYd"] == ["20260101~20261231"]
    assert KEY not in rows[0]["헌재결정례상세링크"]
    client = _client(transport)
    with pytest.raises(ValueError):
        client.search(decided_from="20260101")
    with pytest.raises(ValueError):
        client.search(decided_from="20260230", decided_to="20260301")


def test_a_wrong_page_number_is_an_error() -> None:
    with pytest.raises(ApiError):
        _client(FakeTransport(_json(_list_payload([_row()], 1, 2)))).search()


def test_text_adds_trial_body_state_source_and_keeps_unknown_fields() -> None:
    transport = FakeTransport(
        _json({"아무거나": {"decision": _decision(전문=["첫 줄", "둘째 줄"])}})
    )
    row = _client(transport).text(1)
    assert row["재판부"] == "전원재판부"
    assert row["본문상태"] == "있음"
    assert row["출처"] == "법제처 국가법령정보센터"
    assert row["남는필드"] == "남는다"
    assert row["전문"] == ["첫 줄", "둘째 줄"]
    assert _query(transport.urls[0])["ID"] == ["1"]
    payload = {"decision": _decision(전문=None, 재판부구분코드="999999", 사건명=None)}
    empty = _client(FakeTransport(_json(payload))).text("1")
    assert empty["본문상태"] == "없음"
    assert empty["재판부"] == ""
    assert empty["사건명"] == ""


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html></html>"),
        (200, b"[]"),
        (200, b"{}"),
        (200, json.dumps({"result": "error", "msg": KEY}).encode()),
    ],
)
def test_bad_answers_are_errors_and_mask_the_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport(response)).text(1)
    assert KEY not in str(caught.value)


def test_collect_deduplicates_and_writes_both_csv_files(tmp_path: Path) -> None:
    transport = FakeTransport(
        _json(_list_payload([_row()])),
        _json({"decision": _decision()}),
        _json({"decision": _decision(헌재결정례일련번호="2")}),
    )
    assert (
        collect_detc(tmp_path, oc=KEY, transport=transport, limiter=RateLimiter(0.0)).name
        == "law_detc.csv"
    )
    assert (
        collect_detc_texts(
            tmp_path, ["1", "1", 2], oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        ).name
        == "detc_texts.csv"
    )
    assert len(transport.urls) == 3


@pytest.mark.parametrize("ids", [[], [""], ["abc"], [True], "123"])
def test_wrong_id_lists_stop_before_any_request(ids: Any) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_detc_texts(
            Path("unused"), ids, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        )
    assert transport.urls == []
