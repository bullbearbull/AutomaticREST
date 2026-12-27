"""법령용어 여러 뜻·전체 건수·열 모양 회귀 테스트."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_terms as lt

OC = "round7-terms-oc-1234"


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _meaning(number: int, source: str) -> dict[str, Any]:
    return {
        "법령용어일련번호": number,
        "법령용어명_한글": "가상의말",
        "출처": source,
        "법령용어정의": f"뜻 {number}",
    }


class Fake:
    """응답을 차례로 돌려주고 요청 주소를 적어 둔다."""

    def __init__(self, *replies: tuple[int, bytes]) -> None:
        self.replies = list(replies)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.replies.pop(0)


def _client(fake: Fake) -> lt.TermClient:
    return lt.TermClient(OC, transport=fake, limiter=c.RateLimiter(0.0))


def test_meanings_split_under_sibling_keys_are_all_kept() -> None:
    """뜻이 키마다 나뉘어 와도 뒤쪽 뜻이 사라지지 않는다."""
    payload: dict[str, Any] = {"첫째묶음": [_meaning(1, "가법")], "둘째묶음": [_meaning(2, "나법")]}
    rows = _client(Fake(_json(payload))).term("가상의말")
    assert [row["법령용어일련번호"] for row in rows] == [1, 2]
    assert [row["용어출처"] for row in rows] == ["가법", "나법"]
    assert [row[lt.ORDER_COLUMN] for row in rows] == [1, 2]

    payload = {"첫째": _meaning(1, "가법"), "둘째": _meaning(2, "나법")}
    rows = _client(Fake(_json(payload))).term("가상의말")
    assert [row["법령용어일련번호"] for row in rows] == [1, 2]


def test_total_count_beyond_first_page_fetches_next_page() -> None:
    """전체 건수가 받은 뜻보다 많으면 다음 쪽까지 모아 돌려준다."""
    first = {"totalCnt": "3", "목록": [_meaning(1, "가법"), _meaning(2, "나법")]}
    second = {"totalCnt": "3", "목록": [_meaning(3, "다법")]}
    fake = Fake(_json(first), _json(second))
    rows = _client(fake).term("가상의말")
    assert [row["법령용어일련번호"] for row in rows] == [1, 2, 3]
    pages = [
        urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["page"][0] for url in fake.urls
    ]
    assert pages == ["1", "2"]


def test_empty_list_with_positive_total_is_not_unknown_term() -> None:
    """전체 건수가 있는데 목록이 비면 모르는 용어가 아니라 해석 오류다."""
    fake = Fake(_json({"totalCnt": "3", "목록": []}))
    with pytest.raises(c.ApiError) as err:
        _client(fake).term("가상의말")
    assert err.value.code == "invalid-response"


def test_column_shape_keeps_unknown_scalar_metadata() -> None:
    """열 모양에 전체 건수 같은 낯선 스칼라가 섞여도 뜻을 잃지 않는다."""
    cols = {
        "법령용어명_한글": ["가상의말", "가상의말"],
        "출처": ["가법", "나법"],
        "법령용어정의": ["뜻 1", "뜻 2"],
        "totalCnt": "2",
    }
    rows = _client(Fake(_json({"목록": cols}))).term("가상의말")
    assert [row["용어출처"] for row in rows] == ["가법", "나법"]
    assert [row["totalCnt"] for row in rows] == ["2", "2"]


def test_column_shape_does_not_copy_a_single_entry_value_to_every_row() -> None:
    """용례처럼 뜻마다 다를 수 있는 값이 하나만 오면 모든 행에 복사하지 않는다."""
    cols = {
        "법령용어명_한글": ["가상의말", "가상의말"],
        "법령용어정의": ["뜻 1", "뜻 2"],
        "용례": "예문",
    }
    with pytest.raises(c.ApiError):
        _client(Fake(_json({"목록": cols}))).term("가상의말")
