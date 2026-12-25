"""국가법령정보 조약 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect import client as collect
from automaticrest.collect.presets.law_treaty import (
    FIELD_NAMES,
    SOURCE,
    TreatyClient,
    collect_treaties,
)

TEST_OC = "treaty-oc-1234567890"
SPACE_OC = "treaty oc/with+symbols"
QUOTED_OC = urllib.parse.quote(SPACE_OC, safe="")
PLUS_OC = urllib.parse.quote_plus(SPACE_OC)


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


def _client(transport: collect.Transport, oc: str = TEST_OC) -> TreatyClient:
    return TreatyClient(oc, transport=transport, limiter=collect.RateLimiter(0.0))


def test_text_request_merge_derived_fields_and_key_masking() -> None:
    payload = {
        "x": {
            "basic": {"조약번호": 1234, "조약구분코드": "440101", "조약명_한글": f"조약 {TEST_OC}"},
            "text": {"조약내용": "전문", "기타": "값"},
        }
    }
    transport = FakeTransport([_json(payload)])
    row = _client(transport).text(1234)
    assert _query(transport.urls[0]) == {
        "OC": [TEST_OC],
        "target": ["trty"],
        "ID": ["1234"],
        "chrClsCd": ["010202"],
        "type": ["JSON"],
    }
    assert row["조약번호"] == 1234
    assert row["조약내용"] == "전문"
    assert row["조약명_한글"] == f"조약 {collect.MASK}"
    assert row["기타"] == "값"
    assert row["조약구분"] == "양자조약"
    assert row["언어"] == "ko"
    assert row["본문상태"] == "있음"
    assert row["출처"] == SOURCE
    assert set(FIELD_NAMES) <= row.keys()
    assert TEST_OC not in str(row)


def test_english_without_text_and_unknown_kind() -> None:
    payload = {"x": {"조약번호": 1234, "조약내용": None, "조약구분코드": "999999"}}
    row = _client(FakeTransport([_json(payload)])).text(1234, "en")
    assert row["언어"] == "en"
    assert row["조약내용"] == ""
    assert row["본문상태"] == "없음"
    assert row["조약구분"] == ""
    transport = FakeTransport([_json({"x": {"조약번호": 1234, "조약구분코드": "440102"}})])
    assert _client(transport).text(1234, "en")["조약구분"] == "다자조약"
    assert _query(transport.urls[0])["chrClsCd"] == ["010203"]


@pytest.mark.parametrize(
    ("treaty_id", "language"),
    [
        (0, "ko"),
        (True, "ko"),
        ("123", "ko"),
        (1234, "fr"),
    ],
)
def test_wrong_arguments_stop_before_sending(treaty_id: Any, language: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).text(treaty_id, language)
    assert transport.urls == []


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (_json({"result": "실패", "msg": f"키 {TEST_OC}"})[1], 200, "access-denied"),
        (b"<html>not json</html>", 200, "invalid-response"),
        (b"[]", 200, "invalid-response"),
        (_json({"다른키": {"값": 1}})[1], 200, "invalid-response"),
        (b"<html>server error</html>", 500, "500"),
    ],
)
def test_bad_responses_are_api_errors(body: bytes, status: int, code: str) -> None:
    client = _client(FakeTransport([(status, body)]))
    with pytest.raises(collect.ApiError) as caught:
        client.text(1234)
    assert caught.value.code == code
    assert TEST_OC not in caught.value.message


def test_missing_null_single_object_and_unknown_nested_field() -> None:
    payload = {
        "x": {
            "basic": {"조약번호": 1234, "비고": None},
            "text": {"조약내용": "전문", "추가정보": {"안쪽": "그대로"}},
        }
    }
    row = _client(FakeTransport([_json(payload)])).text(1234)
    assert row["조약번호"] == 1234
    assert row["조약명_한글"] == ""
    assert row["비고"] == ""
    assert row["추가정보"] == {"안쪽": "그대로"}


def test_duplicate_fields_must_agree() -> None:
    same = {"a": {"조약번호": 1234}, "b": [{"조약번호": 1234, "조약내용": "전문"}]}
    assert _client(FakeTransport([_json(same)])).text(1234)["조약내용"] == "전문"
    different = {"a": {"조약번호": 1234}, "b": {"조약번호": 5678}}
    with pytest.raises(collect.ApiError) as caught:
        _client(FakeTransport([_json(different)])).text(1234)
    assert caught.value.code == "invalid-response"


def test_connection_error_masks_raw_and_encoded_key_forms() -> None:
    def failing(url: str, timeout: float) -> tuple[int, bytes]:
        raise collect.ApiConnectionError(f"연결하지 못했습니다: {url}")

    client = TreatyClient(SPACE_OC, transport=failing, limiter=collect.RateLimiter(0.0))
    with pytest.raises(collect.ApiConnectionError) as caught:
        client.text(1234)
    text = str(caught.value)
    assert SPACE_OC not in text and QUOTED_OC not in text and PLUS_OC not in text
    assert collect.MASK in text


def test_collect_deduplicates_and_writes_rows(tmp_path: Path) -> None:
    payload = {"x": {"조약번호": 1234, "조약명_한글": f"조약 {TEST_OC}"}}
    transport = FakeTransport([_json(payload) for _ in range(4)])
    path = collect_treaties(
        tmp_path / "nested",
        [1, 1, 2],
        languages=["ko", "en", "ko"],
        oc=TEST_OC,
        transport=transport,
        limiter=collect.RateLimiter(0.0),
    )
    assert path.name == "treaties.csv" and path.exists()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["언어"] for row in rows] == ["ko", "en", "ko", "en"]
    assert {row["출처"] for row in rows} == {SOURCE}
    assert [_query(url)["ID"][0] for url in transport.urls] == ["1", "1", "2", "2"]
    assert TEST_OC not in path.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize(
    ("ids", "languages"),
    [([], ("ko",)), ([1, 0], ("ko",)), ([1], ("ko", "fr")), ([1], ())],
)
def test_collect_validates_everything_before_sending(
    tmp_path: Path, ids: Any, languages: Any
) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_treaties(tmp_path, ids, languages, oc=TEST_OC, transport=transport)
    assert transport.urls == []


def test_nested_objects_and_a_list_text_are_collected() -> None:
    payload = {"x": {"조약일련번호": "1", "본문": {"조약내용": ["첫 줄", "둘째 줄"]}}}
    row = _client(FakeTransport([_json(payload)])).text(1)
    assert row["조약내용"] == ["첫 줄", "둘째 줄"]
    assert row["본문상태"] == "있음"


def test_the_text_and_the_fields_in_their_own_sections_are_one_row() -> None:
    payload = {
        "BothTrtyService": {
            "조약내용": {"조약내용": "제1조 전문"},
            "조약기본정보": {"조약일련번호": "1", "조약명_한글": "가상 조약", "비고": ""},
            "추가정보": {"체결대상국가한글": "가상국", "국가코드": "null", "남는필드": "값"},
        }
    }
    row = _client(FakeTransport([_json(payload)])).text(1)
    assert (row["조약내용"], row["본문상태"]) == ("제1조 전문", "있음")
    assert (row["조약명_한글"], row["체결대상국가한글"]) == ("가상 조약", "가상국")
    assert (row["국가코드"], row["남는필드"]) == ("", "값")
    assert "조약기본정보" not in row and "추가정보" not in row
