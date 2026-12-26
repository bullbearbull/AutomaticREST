"""조문 변경 이력 프리셋 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_article_history import (
    ArticleHistoryClient,
    collect_article_history,
    collect_articles_changed,
)

KEY = "history-oc-secret-123"


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _law(**changes: Any) -> dict[str, Any]:
    law: dict[str, Any] = {
        "법령ID": "001971",
        "법령명한글": "가나다법",
        "법령일련번호": "1971",
        "공포일자": "20250101",
        "공포번호": "제1호",
        "제개정구분명": "일부개정",
        "소관부처명": "가나다부",
        "소관부처코드": "100000",
        "법령구분명": "법률",
        "시행일자": "20260101",
    }
    law.update(changes)
    return law


def _article(**changes: Any) -> dict[str, Any]:
    article: dict[str, Any] = {
        "조문번호": "000500",
        "변경사유": "문구 개정",
        "조문링크": "https://example.invalid/article",
        "조문변경일": "20251201",
    }
    article.update(changes)
    return article


def _flat_page(rows: object, total: int | None = None, page: int = 1) -> dict[str, Any]:
    section: dict[str, Any] = {"page": page, "rows": rows}
    if total is not None:
        section["totalCnt"] = total
    return {"감싼것": section}


def _client(transport: FakeTransport) -> ArticleHistoryClient:
    return ArticleHistoryClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_article_flat_rows_keep_fields_source_and_plain_numbers() -> None:
    raw = {**_law(), **_article(), "알수없음": None}
    transport = FakeTransport(_json(_flat_page(raw, 1)))
    [row] = _client(transport).article("001971", "제5조")

    assert row["법령명한글"] == "가나다법"
    assert row["조문번호"] == "000500"
    assert row["조"] == 5
    assert row["가지"] == 0
    assert row["알수없음"] == ""
    assert row["출처"] == "법제처 국가법령정보센터"
    assert _query(transport.urls[0])["JO"] == ["000500"]


def test_article_text_with_branch_becomes_six_digits() -> None:
    transport = FakeTransport(_json(_flat_page({**_law(), **_article(조문번호="001002")}, 1)))
    _client(transport).article(1971, "제10조의2")

    assert _query(transport.urls[0])["JO"] == ["001002"]
    assert _query(transport.urls[0])["ID"] == ["1971"]


def test_article_nested_law_and_article_list_are_joined() -> None:
    payload = {"law": _law(조문정보=[_article(조문번호="000100"), _article(조문번호="000200")])}
    rows = _client(FakeTransport(_json(payload), _json({}))).article("001971", 1)

    assert [row["조문번호"] for row in rows] == ["000100", "000200"]
    assert all(row["법령ID"] == "001971" for row in rows)


def test_article_without_total_reads_until_empty_page() -> None:
    transport = FakeTransport(
        _json(_flat_page({**_law(), **_article()})),
        _json({}),
    )
    rows = _client(transport).article("001971", 5)

    assert len(rows) == 1
    assert len(transport.urls) == 2


def test_article_with_total_uses_page_limit_and_stops() -> None:
    transport = FakeTransport(
        _json(_flat_page({**_law(), **_article()}, 101, 1)),
        _json(_flat_page({**_law(), **_article(조문번호="000600")}, 101, 2)),
    )
    rows = _client(transport).article("001971", 5)

    assert len(rows) == 2
    assert len(transport.urls) == 2


def test_article_repeated_page_without_total_stops() -> None:
    page = _flat_page({**_law(), **_article()})
    transport = FakeTransport(_json(page), _json(page))
    rows = _client(transport).article("001971", 5)

    assert len(rows) == 1
    assert len(transport.urls) == 2


def test_changed_repeats_law_fields_and_keeps_law_without_articles() -> None:
    first = _law(법령ID="1", 조문정보=[_article(조문번호="000100"), _article(조문번호="000200")])
    second = _law(법령ID="2", 법령명한글="라마법")
    payload = _flat_page([first, second], 2)
    rows = _client(FakeTransport(_json(payload))).changed("20250101", "20250131")

    assert len(rows) == 3
    assert [row["법령ID"] for row in rows] == ["1", "1", "2"]
    assert rows[-1]["조문번호"] == ""
    assert rows[-1]["조"] == ""
    assert rows[-1]["가지"] == ""


def test_changed_total_counts_laws_not_articles() -> None:
    first = _law(법령ID="1", 조문정보=[_article(), _article(조문번호="000600")])
    second = _law(법령ID="2")
    transport = FakeTransport(
        _json(_flat_page([first], 2, 1)),
        _json(_flat_page([second], 2, 2)),
    )
    rows = _client(transport).changed("20250101", "20250131")

    assert len(rows) == 3
    assert len(transport.urls) == 2


@pytest.mark.parametrize(
    ("start", "end"),
    [("20250230", "20250301"), ("2025-01-01", "20250131"), ("20250201", "20250131")],
)
def test_bad_dates_stop_before_request(start: str, end: str) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).changed(start, end)
    assert transport.urls == []


@pytest.mark.parametrize(
    ("law_id", "article", "branch"),
    [(0, 1, 0), (True, 1, 0), (1, "제10조의2", 100), (1, "제0조", 0), (1, "제10000조", 0)],
)
def test_bad_article_requests_stop_before_sending(
    law_id: object, article: object, branch: int
) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).article(law_id, article, branch)  # type: ignore[arg-type]
    assert transport.urls == []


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
        _client(FakeTransport(response)).article("001971", 5)
    assert KEY not in str(caught.value)


def test_key_is_masked_in_links() -> None:
    raw = {**_law(), **_article(조문링크=f"https://example.invalid/{KEY}")}
    rows = _client(FakeTransport(_json(_flat_page(raw, 1)))).article("001971", 5)
    assert KEY not in json.dumps(rows, ensure_ascii=False)


def test_page_echo_mismatch_is_an_error() -> None:
    payload = _flat_page({**_law(), **_article()}, 1, 2)
    with pytest.raises(ApiError):
        _client(FakeTransport(_json(payload))).article("001971", 5)


def test_collect_article_history_deduplicates_and_writes_csv(tmp_path: Path) -> None:
    transport = FakeTransport(_json(_flat_page({**_law(), **_article()}, 1)))
    path = collect_article_history(
        tmp_path,
        [("001971", "제5조"), ("001971", "제5조")],
        oc=KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )

    assert path.name == "article_history.csv"
    assert len(transport.urls) == 1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["출처"] == "법제처 국가법령정보센터"


def test_collect_articles_changed_writes_csv(tmp_path: Path) -> None:
    path = collect_articles_changed(
        tmp_path,
        "20250101",
        "20250131",
        oc=KEY,
        transport=FakeTransport(_json(_flat_page([_law()], 1))),
        limiter=RateLimiter(0.0),
    )

    assert path.name == "articles_changed.csv"
    assert path.is_file()
