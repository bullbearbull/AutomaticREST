"""법령 판 목록·전문 수집의 아홉 번째 수정 테스트 — 지어낸 법령만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_versions import LawVersionClient, collect_law_versions

OC = "versions-round9-oc"
LAW_ID = "010513"
MST = "166520"
EF_YD = "20200101"
PUB_DATE = "20191201"


class FakeTransport:
    """준비한 응답을 순서대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        return self._responses.pop(0)


def _list_body(pub_date: str) -> bytes:
    body = {
        "LawSearch": {
            "totalCnt": "1",
            "page": "1",
            "law": [
                {
                    "법령일련번호": MST,
                    "법령ID": LAW_ID,
                    "시행일자": EF_YD,
                    "공포일자": pub_date,
                    "공포번호": "100",
                    "법령명한글": "가상법",
                }
            ],
        }
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def _text_body() -> bytes:
    body = {
        "법령": {
            "법령키": "K1",
            "법령일련번호": MST,
            "기본정보": {
                "법령ID": LAW_ID,
                "법령명_한글": "가상법",
                "공포일자": PUB_DATE,
                "공포번호": "100",
                "시행일자": EF_YD,
            },
            "조문": {
                "조문단위": {
                    "조문번호": "1",
                    "조문여부": "조문",
                    "조문내용": "제1조(목적) 시험.",
                }
            },
        }
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def test_versions_strips_padded_promulgated_date() -> None:
    """판 목록의 공포일자 앞뒤 공백을 벗겨 돌려준다."""
    client = LawVersionClient(
        OC,
        transport=FakeTransport([(200, _list_body(f" {PUB_DATE} "))]),
        limiter=RateLimiter(0.0),
    )
    rows = client.versions(LAW_ID)
    assert [row["공포일자"] for row in rows] == [PUB_DATE]


def test_collect_law_versions_handles_padded_promulgated_date(tmp_path: Path) -> None:
    """판 목록의 공포일자에 앞뒤 공백이 있어도 전문 수집이 멈추지 않는다."""
    out = collect_law_versions(
        tmp_path,
        LAW_ID,
        oc=OC,
        transport=FakeTransport([(200, _list_body(f" {PUB_DATE} ")), (200, _text_body())]),
        limiter=RateLimiter(0.0),
    )
    assert out.exists()
    assert (tmp_path / "law_versions_text" / f"{MST}_{EF_YD}.csv").exists()
