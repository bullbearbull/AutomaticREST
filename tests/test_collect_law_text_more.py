"""Additional regression tests for law and decision text collection."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_text import collect_law_text
from automaticrest.collect.presets.prec_text import collect_prec_texts

OC = "fake-law-oc-1234567890"


def _send_payload(payload: object, urls: list[str]) -> Any:
    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        urls.append(url)
        return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    return send


def _law_payload() -> dict[str, Any]:
    return {
        "법령": {
            "기본정보": {"법령ID": "001234", "법령명_한글": "가상법"},
            "조문": {
                "조문단위": [{"조문번호": "1", "조문여부": "전문", "조문내용": "제1조 가상 본문"}]
            },
        }
    }


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_collect_law_text_deduplicates_repeated_ids(tmp_path: Path) -> None:
    urls: list[str] = []
    path = collect_law_text(
        tmp_path,
        ["001234", "001234"],
        oc=OC,
        transport=_send_payload(_law_payload(), urls),
        limiter=RateLimiter(0.0),
    )

    assert len(urls) == 1
    assert len(_read_rows(path)) == 1


def test_collect_prec_texts_deduplicates_numeric_ids_with_leading_zero(tmp_path: Path) -> None:
    urls: list[str] = []
    payload = {"판례정보일련번호": "123", "사건명": "가상 사건", "판례내용": "가상 본문"}
    path = collect_prec_texts(
        tmp_path,
        ["00123", 123, "123"],
        oc=OC,
        transport=_send_payload(payload, urls),
        limiter=RateLimiter(0.0),
    )

    requested = [urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ID"][0] for url in urls]
    assert requested == ["123"]
    assert len(_read_rows(path)) == 1
