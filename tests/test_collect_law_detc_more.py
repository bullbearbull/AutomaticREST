"""Additional regression tests for Constitutional Court decision collection."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_detc import collect_detc_texts

OC = "fake-detc-oc-1234567890"


def test_collect_detc_texts_deduplicates_numeric_ids_with_leading_zero(tmp_path: Path) -> None:
    urls: list[str] = []
    payload: dict[str, Any] = {
        "헌재결정례일련번호": "123",
        "사건명": "가상 사건",
        "전문": "가상 결정 본문",
    }

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        urls.append(url)
        return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    path = collect_detc_texts(
        tmp_path,
        ["00123", 123, "123"],
        oc=OC,
        transport=send,
        limiter=RateLimiter(0.0),
    )

    requested = [urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ID"][0] for url in urls]
    assert requested == ["123"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 1
