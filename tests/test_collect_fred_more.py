"""Additional regression tests for FRED collection."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.fred import collect_fred

KEY = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"


def test_collect_fred_deduplicates_series_ids_case_insensitively(tmp_path: Path) -> None:
    urls: list[str] = []
    payload: dict[str, Any] = {
        "observations": [{"date": "2026-01-01", "value": "1.25"}],
        "count": 1,
        "offset": 0,
    }

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        urls.append(url)
        return 200, json.dumps(payload).encode("utf-8")

    path = collect_fred(
        tmp_path,
        ["FAKE", "fake", "Fake"],
        auth_key=KEY,
        transport=send,
        limiter=RateLimiter(0.0),
    )

    requested = [
        urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["series_id"][0] for url in urls
    ]
    assert requested == ["FAKE"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    assert rows[0]["series_id"] == "FAKE"
