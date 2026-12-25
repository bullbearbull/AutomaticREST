"""법령 체계도 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiConnectionError, ApiError, RateLimiter
from automaticrest.collect.presets.law_tree import (
    BASIC_FIELDS,
    KEY_ENV_VAR,
    MAX_DEPTH,
    SOURCE,
    TreeClient,
    collect_law_tree,
)

TEST_OC = "tree-oc-1234567890"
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


def _client(transport: FakeTransport | RaisingTransport, oc: str = TEST_OC) -> TreeClient:
    return TreeClient(oc, transport=transport, limiter=RateLimiter(0.0))


def _law(serial: int, name: str, kind: str = "법률", **extra: Any) -> dict[str, Any]:
    basic = {
        "법령ID": f"ID{serial}",
        "법령일련번호": str(serial),
        "공포일자": "20260101",
        "공포번호": "1",
        "법종구분": kind,
        "법령명": name,
        "시행일자": "20260701",
        "제개정구분": "제정",
        "본문상세링크": f"https://example.test/{serial}",
    }
    basic.update(extra.pop("basic_extra", {}))
    return {"기본정보": basic, **extra}


def _payload(root: object) -> dict[str, Any]:
    return {"unknownOuter": [{"anotherWrapper": root}]}


def _chain(depth: int) -> dict[str, Any]:
    node = _law(1, "마지막")
    for serial in range(2, depth + 1):
        node = _law(serial, f"법령{serial}", 상하위법={"시행령": node})
    return node


def test_request_url_has_the_documented_shape() -> None:
    transport = FakeTransport([_json(_payload(_law(100, "기준 법률")))])
    rows = _client(transport).tree("000100")

    query = _query(transport.urls[0])
    assert transport.urls[0].startswith("https://www.law.go.kr/DRF/lawService.do?")
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["lsStmd"]
    assert query["MST"] == ["100"]
    assert query["type"] == ["JSON"]
    assert rows[0]["기준_법령일련번호"] == "100"


def test_oc_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "env-tree-oc")
    transport = FakeTransport([_json(_payload(_law(1, "법률")))])
    TreeClient(transport=transport, limiter=RateLimiter(0.0)).tree(1)
    assert _query(transport.urls[0])["OC"] == ["env-tree-oc"]


def test_repr_masks_the_key() -> None:
    transport = FakeTransport([])
    assert TEST_OC not in repr(_client(transport))
    assert MASK in repr(_client(transport))


@pytest.mark.parametrize("mst", [0, -1, True, 1.5, "", "  ", "12x", "\uff11", "0", "000"])
def test_wrong_mst_stops_before_sending(mst: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).tree(mst)
    assert transport.urls == []


def test_tree_is_preorder_with_depth_parent_and_group() -> None:
    grandchild = _law(300, "시행규칙", "시행규칙")
    child = _law(200, "시행령", "시행령", 상하위법={"시행규칙": grandchild})
    sibling = _law(201, "다른 시행령", "시행령")
    unknown = _law(400, "행정규칙", "행정규칙")
    root = _law(
        100,
        "기준 법률",
        상하위법={"시행령": [child, sibling], "모르는 그룹": unknown},
    )
    transport = FakeTransport([_json(_payload(root))])

    rows = _client(transport).tree(100)

    assert [row["법령일련번호"] for row in rows] == ["100", "200", "300", "201", "400"]
    assert [row["순서"] for row in rows] == [1, 2, 3, 4, 5]
    assert [row["단계"] for row in rows] == [1, 2, 3, 2, 2]
    assert [row["상위_법령일련번호"] for row in rows] == ["", "100", "200", "100", "100"]
    assert [row["구분"] for row in rows] == [
        "법률",
        "시행령",
        "시행규칙",
        "시행령",
        "모르는 그룹",
    ]
    assert {row["기준_법령일련번호"] for row in rows} == {"100"}
    assert {row["출처"] for row in rows} == {SOURCE}


def test_single_object_can_replace_a_one_item_list() -> None:
    root = _law(1, "법률", 상하위법={"시행령": _law(2, "시행령", "시행령")})
    transport = FakeTransport([_json([_payload(root)])])
    rows = _client(transport).tree(1)
    assert [row["법령일련번호"] for row in rows] == ["1", "2"]


def test_same_law_in_two_places_produces_two_rows() -> None:
    shared = _law(2, "같은 법령", "행정규칙")
    root = _law(1, "법률", 상하위법={"시행령": [shared], "행정규칙": [shared]})
    transport = FakeTransport([_json(_payload(root))])
    rows = _client(transport).tree(1)
    assert [row["법령일련번호"] for row in rows] == ["1", "2", "2"]
    assert [row["구분"] for row in rows] == ["법률", "시행령", "행정규칙"]


def test_unknown_group_name_is_kept() -> None:
    root = _law(1, "법률", 상하위법={"전혀 다른 분류": _law(2, "다른 법", "기타")})
    transport = FakeTransport([_json(_payload(root))])
    assert _client(transport).tree(1)[1]["구분"] == "전혀 다른 분류"


def test_missing_and_null_fields_become_empty_and_unknown_is_kept() -> None:
    root = _law(
        1,
        "법률",
        basic_extra={"법령명": None, "unknownField": "  그대로  ", "nullUnknown": None},
        topUnknown="상위 객체 필드",
    )
    transport = FakeTransport([_json(_payload(root))])
    row = _client(transport).tree(1)[0]
    assert row["법령명"] == ""
    assert row["공포일자"] == "20260101"
    assert row["unknownField"] == "  그대로  "
    assert row["nullUnknown"] == ""
    assert row["topUnknown"] == "상위 객체 필드"
    for field in BASIC_FIELDS:
        assert field in row


def test_depth_twenty_is_allowed() -> None:
    transport = FakeTransport([_json(_payload(_chain(MAX_DEPTH)))])
    rows = _client(transport).tree(MAX_DEPTH)
    assert len(rows) == MAX_DEPTH
    assert rows[-1]["단계"] == MAX_DEPTH


def test_depth_over_twenty_is_an_api_error() -> None:
    transport = FakeTransport([_json(_payload(_chain(MAX_DEPTH + 1)))])
    with pytest.raises(ApiError) as caught:
        _client(transport).tree(MAX_DEPTH + 1)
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
        _client(transport).tree(1)
    assert caught.value.code == "invalid-response"


def test_wrong_key_response_is_masked() -> None:
    transport = FakeTransport(
        [_json({"result": "fail", "msg": f"bad key {TEST_OC} and {urllib.parse.quote(TEST_OC)}"})]
    )
    with pytest.raises(ApiError) as caught:
        _client(transport).tree(1)
    assert caught.value.code == "access-denied"
    assert TEST_OC not in str(caught.value)
    assert urllib.parse.quote(TEST_OC) not in str(caught.value)
    assert MASK in str(caught.value)


def test_transport_error_masks_the_key() -> None:
    transport = RaisingTransport()
    with pytest.raises(ApiConnectionError) as caught:
        _client(transport).tree(1)
    assert TEST_OC not in str(caught.value)
    assert MASK in str(caught.value)


def test_key_inside_link_and_unknown_field_is_masked() -> None:
    root = _law(
        1,
        "법률",
        basic_extra={"본문상세링크": f"https://example.test/{TEST_OC}", "unknown": TEST_OC},
    )
    transport = FakeTransport([_json(_payload(root))])
    row = _client(transport).tree(1)[0]
    assert row["본문상세링크"] == f"https://example.test/{MASK}"
    assert row["unknown"] == MASK
    assert TEST_OC not in json.dumps(row, ensure_ascii=False)


def test_collect_deduplicates_and_writes_law_tree_csv(tmp_path: Path) -> None:
    transport = FakeTransport(
        [
            _json(_payload(_law(2, "둘째 법률"))),
            _json(_payload(_law(1, "첫째 법률"))),
        ]
    )
    path = collect_law_tree(
        tmp_path,
        [2, 1, 2, "0001"],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path == tmp_path / "law_tree.csv"
    assert [_query(url)["MST"][0] for url in transport.urls] == ["2", "1"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["법령명"] for row in rows] == ["둘째 법률", "첫째 법률"]
    assert {row["출처"] for row in rows} == {SOURCE}


def test_collect_masks_the_key_in_the_file(tmp_path: Path) -> None:
    root = _law(1, "법률", basic_extra={"본문상세링크": TEST_OC})
    transport = FakeTransport([_json(_payload(root))])
    path = collect_law_tree(
        tmp_path,
        [1],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    text = path.read_text(encoding="utf-8-sig")
    assert TEST_OC not in text
    assert MASK in text


@pytest.mark.parametrize("msts", [[], [1, "bad"], [0], "12"])
def test_collect_rejects_bad_ids_before_sending(tmp_path: Path, msts: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_law_tree(
            tmp_path,
            msts,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
