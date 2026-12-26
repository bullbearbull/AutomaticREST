"""조문 변경 이력 회귀 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_article_history import collect_article_history

KEY = "history-oc-secret-123"


class FakeTransport:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        payload = {
            "감싼것": {
                "page": 1,
                "totalCnt": 1,
                "법령ID": "001971",
                "법령명한글": "가나다법",
                "조문번호": "000500",
            }
        }
        return 200, json.dumps(payload, ensure_ascii=False).encode()


def test_equivalent_law_ids_are_deduplicated(tmp_path: Path) -> None:
    transport = FakeTransport()

    path = collect_article_history(
        tmp_path,
        [("001971", "제5조"), (1971, 5)],
        oc=KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )

    assert len(transport.urls) == 1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 1
