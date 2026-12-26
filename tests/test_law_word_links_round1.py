"""용어 연계 프리셋 첫 점검 라운드의 재현 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_word_links import collect_word_links

TEST_OC = "word-link-oc-1234567890"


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


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _link(term: str, code: str = "140301") -> dict[str, Any]:
    return {"연계용어id": "77", "법령용어명": term, "용어관계코드": code}


def test_listed_word_with_spaces_is_queried_and_linked_once(tmp_path: Path) -> None:
    """목록에 앞뒤 공백만 다른 같은 낱말이 둘이면 한 번만 묻고 한 번만 싣는다."""
    listing = {
        "검색결과개수": "2",
        "page": "1",
        "낱말": [
            {"일상용어 id": "1", "일상용어명": "민원"},
            {"일상용어 id": "2", "일상용어명": " 민원 "},
        ],
    }
    links = {"일상용어명": "민원", "연계": [_link("가나다용어")]}
    transport = FakeTransport(
        [_json(listing), _json(links), _json(links), _json({"법령용어명": "가나다용어"})]
    )
    folder = collect_word_links(tmp_path, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0))
    queries = [_query(url)["query"][0] for url in transport.urls if "query" in _query(url)]
    assert queries.count("민원") == 1
    rows = _read_csv(folder / "word_links.csv")
    assert [row["검색어"] for row in rows] == ["민원"]


def test_linked_term_with_spaces_asks_articles_once(tmp_path: Path) -> None:
    """연계된 법령용어명이 앞뒤 공백만 다른 채 겹치면 조문을 한 번만 묻는다."""
    links = {"일상용어명": "민원", "연계": [_link("가나다용어"), _link(" 가나다용어 ", "140305")]}
    article = {"법령용어명": "가나다용어", "조문": [{"연계법령id": "001234", "조번호": "1"}]}
    transport = FakeTransport([_json(links), _json(article), _json(article)])
    folder = collect_word_links(
        tmp_path, words=["민원"], oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0)
    )
    assert len(transport.urls) == 2
    assert [_query(url)["query"][0] for url in transport.urls[1:]] == ["가나다용어"]
    rows = _read_csv(folder / "term_articles.csv")
    assert [row["검색어"] for row in rows] == ["가나다용어"]


def test_blank_linked_term_is_skipped_instead_of_stopping(tmp_path: Path) -> None:
    """법령용어명이 공백뿐인 연계는 건너뛰고 나머지 수집을 마친다."""
    links = {"일상용어명": "민원", "연계": [_link("가나다용어"), _link("   ", "140305")]}
    article = {"법령용어명": "가나다용어", "조문": [{"연계법령id": "001234", "조번호": "1"}]}
    transport = FakeTransport([_json(links), _json(article)])
    folder = collect_word_links(
        tmp_path, words=["민원"], oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0)
    )
    assert len(transport.urls) == 2
    rows = _read_csv(folder / "term_articles.csv")
    assert [row["검색어"] for row in rows] == ["가나다용어"]
