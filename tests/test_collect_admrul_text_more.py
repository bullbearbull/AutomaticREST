"""Additional regression tests for administrative rule and ordinance text."""

from __future__ import annotations

import json
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.ordin_text import OrdinTextClient

OC = "fake-ordin-oc-1234567890"


def test_ordinance_branch_number_uses_the_branch_slot() -> None:
    payload: dict[str, Any] = {
        "응답": {
            "자치법규": {
                "자치법규ID": "100",
                "자치법규일련번호": "1234567",
                "자치법규명": "가상 조례",
            },
            "조문": [
                {
                    "조문번호": "000100",
                    "조문가지번호": "2",
                    "조문여부": "Y",
                    "조제목": "가지조",
                    "조내용": "가지조 본문",
                }
            ],
        }
    }

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    rows = OrdinTextClient(OC, transport=send, limiter=RateLimiter(0.0)).text(mst=1)

    assert len(rows) == 1
    assert rows[0]["번호"] == "000100"
    assert rows[0]["가지번호"] == "2"
    assert "조문가지번호" not in rows[0]
