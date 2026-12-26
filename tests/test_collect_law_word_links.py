"""국가법령정보 용어 연계 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_word_links import (
    SOURCE_VALUE,
    WordLinkClient,
    antonyms,
    collect_word_links,
    narrower_terms,
    synonyms,
    wider_terms,
)

TEST_OC = "word-link-oc-1234567890"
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


def _client(transport: FakeTransport) -> WordLinkClient:
    return WordLinkClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def _link(code: str = "140301", word: str = "동의어", note: str = "첫째 뜻") -> dict[str, Any]:
    return {
        "연계용어 id": "77",
        "법령용어명": "가나다용어",
        "비고": note,
        "용어관계코드": code,
        "용어관계": word,
        "용어간관계 링크": f"https://example.invalid/?OC={TEST_OC}",
        "조문간관계링크": "https://example.invalid/jo",
        "낯선필드": "그대로 둔다",
    }


def test_everyday_words_pages_and_masks_key_in_link() -> None:
    first = {
        "검색": {
            "검색결과개수": "101",
            "page": "1",
            "numOfRows": "100",
            "낱말": [
                {
                    "일상용어 id": str(i),
                    "일상용어명": f"낱말{i}",
                    "출처": "서비스출처",
                    "용어간관계 링크": f"https://example.invalid/?OC={TEST_OC}",
                }
                for i in range(100)
            ],
        }
    }
    second = {
        "검색결과개수": 101,
        "page": 2,
        "낱말": {"일상용어id": "100", "일상용어명": "마지막낱말"},
    }
    transport = FakeTransport([_json(first), _json(second)])
    rows = _client(transport).everyday_words()
    assert len(rows) == 101
    assert rows[0]["일상용어명"] == "낱말0"
    assert rows[0]["용어출처"] == "서비스출처"
    assert rows[0]["출처"] == SOURCE_VALUE
    assert TEST_OC not in str(rows)
    assert MASK in str(rows[0]["용어간관계링크"])
    assert [_query(url)["page"][0] for url in transport.urls] == ["1", "2"]
    assert all(_query(url)["display"] == ["100"] for url in transport.urls)
    assert all(_query(url)["target"] == ["dlytrm"] for url in transport.urls)


def test_legal_terms_nested_shape_keeps_meanings_apart() -> None:
    payload = {
        "결과": {
            "일상용어명": "주가조작",
            "출처": "서비스출처",
            "연계": [_link(note="첫째 뜻"), _link("140302", "반의어", "둘째 뜻")],
        }
    }
    transport = FakeTransport([_json(payload)])
    rows = _client(transport).legal_terms_for("주가조작")
    assert [row["비고"] for row in rows] == ["첫째 뜻", "둘째 뜻"]
    assert [row["일상용어명"] for row in rows] == ["주가조작", "주가조작"]
    assert rows[0]["낯선필드"] == "그대로 둔다"
    assert rows[0]["출처"] == SOURCE_VALUE
    assert TEST_OC not in str(rows)
    assert _query(transport.urls[0])["target"] == ["dlytrmRlt"]
    assert _query(transport.urls[0])["query"] == ["주가조작"]
    assert synonyms(rows) == [rows[0]]
    assert antonyms(rows) == [rows[1]]


def test_legal_terms_flat_and_columnar_shapes() -> None:
    flat = {"일상용어명": "민원", **_link()}
    rows = _client(FakeTransport([_json(flat)])).legal_terms_for("민원")
    assert len(rows) == 1 and rows[0]["법령용어명"] == "가나다용어"

    columnar = {
        "일상용어명": ["민원", "민원"],
        "법령용어명": ["가용어", "나용어"],
        "용어관계코드": ["140303", "140304"],
        "비고": [None, "둘째"],
    }
    rows = _client(FakeTransport([_json({"묶음": columnar})])).legal_terms_for("민원")
    assert [row["용어관계"] for row in rows] == ["상위어", "하위어"]
    assert rows[0]["비고"] == ""
    assert wider_terms(rows) == [rows[0]]
    assert narrower_terms(rows) == [rows[1]]


def test_everyday_words_for_and_no_links() -> None:
    payload = {
        "법령용어명": "가나다용어",
        "연계": {"연계용어id": "5", "일상용어명": "쉬운말", "용어관계": "동의어"},
    }
    transport = FakeTransport([_json(payload), _json({"일상용어명": "없는말"})])
    client = _client(transport)
    rows = client.everyday_words_for("가나다용어")
    assert rows[0]["일상용어명"] == "쉬운말"
    assert rows[0]["용어관계코드"] == "140301"
    assert _query(transport.urls[0])["target"] == ["lstrmRlt"]
    assert client.legal_terms_for("없는말") == []


def test_articles_for_and_terms_in() -> None:
    articles = {
        "법령용어 id": "9",
        "법령용어명": "가나다용어",
        "비고": "뜻 하나",
        "조문": {
            "연계법령 id": "001234",
            "법령명": "가나다법",
            "조번호": "4",
            "조가지번호": "2",
            "조문내용": "제4조의2 내용",
            "용어구분코드": "01",
            "용어구분": "정의",
        },
    }
    terms = {
        "법령명": "가나다법",
        "조번호": "4",
        "조가지번호": "2",
        "조문내용": "제4조의2 내용",
        "용어": [{"연계용어id": "9", "법령용어명": "가나다용어", "용어구분": "정의"}],
    }
    transport = FakeTransport([_json(articles), _json(terms)])
    client = _client(transport)
    rows = client.articles_for("가나다용어")
    assert rows[0]["법령용어id"] == "9"
    assert rows[0]["연계법령id"] == "001234"
    assert rows[0]["비고"] == "뜻 하나"
    rows = client.terms_in("001234", 4, branch=2)
    assert rows[0]["법령ID"] == "001234"
    assert rows[0]["법령용어명"] == "가나다용어"
    assert _query(transport.urls[1])["target"] == ["joRltLstrm"]
    assert _query(transport.urls[1])["ID"] == ["001234"]
    assert _query(transport.urls[1])["JO"] == ["000402"]


@pytest.mark.parametrize(
    "body",
    [
        _json({"result": "실패", "msg": f"키 {TEST_OC} 가 틀립니다"}),
        (200, b"<html>no</html>"),
        _json({"낯선것": "값"}),
        _json({"검색결과개수": "3"}),
    ],
)
def test_bad_answers_are_api_errors_and_key_is_masked(body: tuple[int, bytes]) -> None:
    client = _client(FakeTransport([body]))
    with pytest.raises(ApiError) as caught:
        client.legal_terms_for("민원")
    assert TEST_OC not in str(caught.value)


@pytest.mark.parametrize("what", ["일상용어", "법령용어-조문 연계 정보"])
def test_a_notice_that_nothing_matches_is_an_empty_list(what: str) -> None:
    """없는 낱말이나 조문을 물으면 오류가 아니라 연결이 없는 것이다."""
    notice = _json({"Law": f"일치하는 {what}가 없습니다. 검색조건을 확인하여 주십시오."})
    client = _client(FakeTransport([notice] * 4))

    assert client.legal_terms_for("없는말") == []
    assert client.everyday_words_for("없는말") == []
    assert client.articles_for("없는말") == []
    assert client.terms_in("001234", 9999) == []


def test_another_notice_or_a_missing_word_list_is_still_an_error() -> None:
    other = _json({"Law": "잠시 뒤에 다시 시도하여 주십시오."})
    with pytest.raises(ApiError):
        _client(FakeTransport([other])).legal_terms_for("가나다")
    nothing = _json({"Law": "일치하는 일상용어가 없습니다."})
    with pytest.raises(ApiError):
        _client(FakeTransport([nothing])).everyday_words()


def test_wrong_input_sends_nothing() -> None:
    transport = FakeTransport([])
    client = _client(transport)
    calls: list[Callable[[], object]] = [
        lambda: client.legal_terms_for(" "),
        lambda: client.articles_for(""),
        lambda: client.terms_in("123", 1),
        lambda: client.terms_in("001234", 0),
        lambda: client.terms_in("001234", 1, branch=-1),
        lambda: client.terms_in("001234", True),
    ]
    for call in calls:
        with pytest.raises(ValueError):
            call()
    assert transport.urls == []


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_collect_records_failure_and_continues(tmp_path: Path) -> None:
    transport = FakeTransport(
        [
            _json({"일상용어명": "좋은말", "연계": [_link()]}),
            _json({"낯선것": 1}),
            _json(
                {
                    "법령용어명": "가나다용어",
                    "조문": [{"연계법령id": "001234", "법령명": "가나다법", "조번호": "1"}],
                }
            ),
            _json(
                {
                    "법령명": "가나다법",
                    "조번호": "1",
                    "용어": [{"연계용어id": "9", "법령용어명": "가나다용어"}],
                }
            ),
        ]
    )
    out = collect_word_links(
        tmp_path,
        words=["좋은말", "나쁜말"],
        law_id="001234",
        articles=[1],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert out == tmp_path
    assert len(_read_csv(tmp_path / "word_links.csv")) == 1
    assert len(_read_csv(tmp_path / "term_articles.csv")) == 2
    failed = _read_csv(tmp_path / "word_links_failed.csv")
    assert failed[0]["검색어"] == "나쁜말"
    assert failed[0]["오류종류"] == "invalid-response"


def test_collect_without_words_walks_list_and_wrong_key_stops(tmp_path: Path) -> None:
    listing = {
        "검색결과개수": "1",
        "page": "1",
        "낱말": [{"일상용어id": "1", "일상용어명": "쉬운말"}],
    }
    transport = FakeTransport(
        [_json(listing), _json({"일상용어명": "쉬운말", "연계": [_link()]}), _json({"조문": []})]
    )
    collect_word_links(tmp_path, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0))
    assert len(_read_csv(tmp_path / "word_links.csv")) == 1

    bad = FakeTransport([_json({"result": "실패", "msg": "키가 틀립니다"})])
    with pytest.raises(ApiError):
        collect_word_links(
            tmp_path / "bad",
            words=["쉬운말"],
            oc=TEST_OC,
            transport=bad,
            limiter=RateLimiter(0.0),
        )


def test_parent_note_without_links_is_empty() -> None:
    payload = {"응답": {"법령용어명": "가나다용어", "비고": ""}}
    client = _client(FakeTransport([_json(payload)]))
    assert client.everyday_words_for("가나다용어") == []


@pytest.mark.parametrize("extra", ["뜻밖의 글", {"용어간관계링크": "https://example.invalid/x"}])
def test_unreadable_item_in_link_list_is_an_error(extra: object) -> None:
    payload = {"응답": {"일상용어명": "낱말", "연계용어": [_link(), extra]}}
    client = _client(FakeTransport([_json(payload)]))
    with pytest.raises(ApiError, match="읽지 못한 항목"):
        client.legal_terms_for("낱말")


def test_failed_article_is_recorded_and_links_are_kept(tmp_path: Path) -> None:
    links = {"응답": {"일상용어명": "낱말", "연계용어": [_link()]}}
    used = {"응답": {"법령용어명": "가나다용어", "조문": [{"연계법령id": "000001", "조번호": "1"}]}}
    transport = FakeTransport([_json(links), _json(used), (500, b"<html>")])
    folder = collect_word_links(
        tmp_path,
        ["낱말"],
        "000001",
        [1],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert (folder / "word_links.csv").exists()
    failed = (folder / "word_links_failed.csv").read_text(encoding="utf-8-sig")
    assert "000001 제1조" in failed
