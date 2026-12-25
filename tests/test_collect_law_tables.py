import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_tables import LawTableClient, collect_law_tables

KEY = "test-secret"


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _row(number: str | int = 1, **changes: Any) -> dict[str, Any]:
    row = {
        "별표일련번호": str(number),
        "별표명": f"{KEY} 별표",
        "별표서식파일링크": "/LSW/flDownload.do?flSeq=1",
        "별표서식PDF파일링크": "https://www.law.go.kr/a.pdf",
    }
    row.update(changes)
    return row


def _page(rows: object, total: int = 1, page: int = 1) -> tuple[int, bytes]:
    return 200, _json({"x": {"target": "licbyl", "totalCnt": total, "page": page, "rows": rows}})


def _client(transport: FakeTransport) -> LawTableClient:
    return LawTableClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def test_search_pages_and_sends_parameters() -> None:
    transport = FakeTransport(
        _page([_row(i) for i in range(1, 101)], 101, 1), _page([_row(101)], 101, 2)
    )
    rows = _client(transport).search("가상", 1, 3, 101)
    assert len(rows) == 101
    assert rows[0]["출처"] == "법제처 국가법령정보센터"
    assert KEY not in json.dumps(rows, ensure_ascii=False)
    assert [_query(url)["page"][0] for url in transport.urls] == ["1", "2"]
    assert _query(transport.urls[0])["knd"] == ["3"]


@pytest.mark.parametrize(
    ("body", "suffix"),
    [
        (b"%PDF-1.7\n", ".pdf"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", ".hwp"),
        (b"PK\x03\x04rest", ".hwpx"),
    ],
)
def test_download_detects_type_and_uses_number_name(
    body: bytes, suffix: str, tmp_path: Path
) -> None:
    transport = FakeTransport((200, body))
    path = _client(transport).download(_row("0007"), tmp_path)
    assert path.name == f"0007{suffix}"
    assert path.read_bytes() == body
    assert urlsplit(transport.urls[0]).scheme == "https"


@pytest.mark.parametrize(
    "url", ["http://www.law.go.kr/a", "https://example.com/a", "https://www.law.go.kr:444/a"]
)
def test_download_rejects_other_addresses_before_request(url: str, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ApiError):
        _client(transport).download(_row(별표서식파일링크=url), tmp_path, pdf=False)
    assert transport.urls == []


def test_download_rejects_html_and_leaves_no_file(tmp_path: Path) -> None:
    with pytest.raises(ApiError):
        _client(FakeTransport((200, b"<html>wrong</html>"))).download(_row(), tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html>wrong</html>"),
        (200, b"not json"),
        (200, _json({"result": "error", "msg": f"bad {KEY}"})),
        (200, _json({"x": {"other": "value"}})),
    ],
)
def test_bad_search_answers_are_api_errors_and_mask_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport(response)).search("가상")
    assert KEY not in str(exc.value)


def test_collect_continues_after_file_error(tmp_path: Path) -> None:
    transport = FakeTransport(
        _page([_row(1), _row(2)]),
        (200, b"<html>wrong</html>"),
        (200, b"%PDF-1.7\n"),
    )
    path = collect_law_tables(
        tmp_path, "가상", files=True, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert path.name == "law_tables.csv"
    assert (tmp_path / "law_tables" / "2.pdf").is_file()
    text = path.read_text(encoding="utf-8-sig")
    assert "파일오류" in text and "law_tables/2.pdf" in text


def test_collect_stops_on_access_denied(tmp_path: Path) -> None:
    transport = FakeTransport(
        _page([_row(1), _row(2)]), (403, _json({"result": "error", "msg": f"no {KEY}"}))
    )
    with pytest.raises(ApiError) as exc:
        collect_law_tables(
            tmp_path, "가상", files=True, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        )
    assert exc.value.code == "access-denied"
    assert KEY not in str(exc.value)


def test_collect_without_files_writes_empty_file_columns(tmp_path: Path) -> None:
    transport = FakeTransport(_page([_row(1)]))
    path = collect_law_tables(
        tmp_path, "가상", oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert "파일" in path.read_text(encoding="utf-8-sig")
    assert not (tmp_path / "law_tables").exists()


def test_no_results_is_an_empty_list() -> None:
    body = _json({"x": {"target": "licbyl", "totalCnt": "0", "page": "1"}})
    assert _client(FakeTransport((200, body))).search("가상") == []


def test_a_row_without_a_link_keeps_the_others(tmp_path: Path) -> None:
    transport = FakeTransport(
        _page([_row(1, 별표서식PDF파일링크=""), _row(2)], 2), (200, b"%PDF-1.7\n")
    )
    path = collect_law_tables(
        tmp_path, "가상", files=True, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert "파일 링크가 없습니다." in path.read_text(encoding="utf-8-sig")
    assert (tmp_path / "law_tables" / "2.pdf").is_file()
