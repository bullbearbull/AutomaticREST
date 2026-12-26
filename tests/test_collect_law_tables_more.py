"""법령 별표·서식 수집의 중복 행 파일 결과 처리를 확인한다."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_tables import collect_law_tables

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
        "별표명": "가상 별표",
        "별표서식파일링크": f"/LSW/flDownload.do?flSeq={number}",
        "별표서식PDF파일링크": f"https://www.law.go.kr/{number}.pdf",
    }
    row.update(changes)
    return row


def _page(rows: object, total: int = 1, page: int = 1) -> tuple[int, bytes]:
    return 200, _json({"x": {"target": "licbyl", "totalCnt": total, "page": page, "rows": rows}})


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_duplicate_table_number_shares_downloaded_file_path(tmp_path: Path) -> None:
    transport = FakeTransport(
        _page([_row(1), _row(1, 별표명="가상 별표(중복)")], total=2),
        (200, b"%PDF-1.7\n"),
    )
    path = collect_law_tables(
        tmp_path, "가상", files=True, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    rows = _read_csv(path)
    assert len(transport.urls) == 2
    assert [(r["별표일련번호"], r["파일"], r["파일오류"]) for r in rows] == [
        ("1", "law_tables/1.pdf", ""),
        ("1", "law_tables/1.pdf", ""),
    ]


def test_duplicate_table_number_shares_download_error(tmp_path: Path) -> None:
    transport = FakeTransport(
        _page([_row(1), _row(1, 별표명="가상 별표(중복)")], total=2),
        (200, b"<html>wrong</html>"),
    )
    path = collect_law_tables(
        tmp_path, "가상", files=True, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    rows = _read_csv(path)
    assert len(transport.urls) == 2
    assert rows[0]["파일"] == ""
    assert rows[1]["파일"] == ""
    assert rows[0]["파일오류"] != ""
    assert rows[1]["파일오류"] == rows[0]["파일오류"]
