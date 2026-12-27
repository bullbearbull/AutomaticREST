"""자치법규 본문의 나란한 부칙 목록 회귀 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.ordin_text import OrdinTextClient

OC = "round7-ordin-oc-12345678"


class FakeTransport:
    """준비한 응답 하나를 돌려준다."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return 200, self._body


def _client(payload: object) -> OrdinTextClient:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return OrdinTextClient(OC, transport=FakeTransport(body), limiter=RateLimiter(0.0))


def _payload(**sections: Any) -> dict[str, Any]:
    """실제 응답처럼 자치법규기본정보와 조문·부칙을 나란히 둔다."""
    ordinance = {
        "자치법규ID": "2000111",
        "자치법규일련번호": "12345",
        "자치법규명": "가상시 테스트 조례",
        "자치법규종류": "C0001",
        "지자체기관명": "가상시",
        "공포일자": "20260101",
        "공포번호": "7825",
        "시행일자": "20260101",
        "제개정정보": "일부개정",
        "담당부서명": "가상과",
    }
    return {"LawService": {"자치법규기본정보": ordinance, **sections}}


def test_side_by_side_addenda_give_one_row_each() -> None:
    payload = _payload(
        **{
            "조문": {
                "조": [
                    {
                        "조문번호": "000100",
                        "조문여부": "Y",
                        "조제목": "목적",
                        "조내용": "제1조(목적) 가상 조례는 목적을 정한다.",
                    }
                ]
            },
            "부칙": {
                "부칙공포일자": ["20250101", "20260101"],
                "부칙공포번호": ["41", "42"],
                "부칙내용": [
                    "첫 부칙은 공포한 날부터 시행한다.",
                    "둘째 부칙은 2026년 1월 1일부터 시행한다.",
                ],
            },
        }
    )
    rows = _client(payload).text(mst=1)
    assert [
        (row["순서"], row["구분"], row["번호"], row.get("부칙공포일자", ""), row["내용"])
        for row in rows
    ] == [
        (1, "조", "000100", "", "제1조(목적) 가상 조례는 목적을 정한다."),
        (2, "부칙", "41", "20250101", "첫 부칙은 공포한 날부터 시행한다."),
        (3, "부칙", "42", "20260101", "둘째 부칙은 2026년 1월 1일부터 시행한다."),
    ]


def test_side_by_side_addenda_join_each_addendum_lines() -> None:
    payload = _payload(
        **{
            "부칙": {
                "부칙공포일자": ["20250101", "20260101"],
                "부칙공포번호": ["41", "42"],
                "부칙내용": [
                    "첫 부칙은 공포한 날부터 시행한다.",
                    ["둘째 부칙 제1조", "둘째 부칙 제2조"],
                ],
            }
        }
    )
    rows = _client(payload).text(id=1)
    assert [(row["구분"], row["번호"], row["내용"]) for row in rows] == [
        ("부칙", "41", "첫 부칙은 공포한 날부터 시행한다."),
        ("부칙", "42", "둘째 부칙 제1조\n둘째 부칙 제2조"),
    ]
