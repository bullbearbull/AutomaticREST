"""학교·공공기관 규정 본문 6차 점검 — 빈 본문·나란한 목록·껍질 필드."""

from __future__ import annotations

import json
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.school_text import SchoolRuleClient

KEY = "school-oc-12345678"
RULE_ID = "2200000075994"


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _rule(**changes: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "행정규칙일련번호": RULE_ID,
        "행정규칙명": "가나다대학교 학칙",
        "행정규칙종류": "학칙",
        "행정규칙종류코드": "100",
        "발령일자": "20250101",
        "발령번호": "제1호",
        "제개정구분명": "제정",
        "제개정구분코드": "100",
        "조문형식여부": "Y",
        "행정규칙ID": "200001",
        "소관부처명": "교육부",
        "소관부처코드": "100000",
        "담당부서기관코드": "100001",
        "담당부서기관명": "가나다과",
        "현행여부": "Y",
        "생성일자": "20250101",
    }
    rule.update(changes)
    return rule


def _payload(**changes: Any) -> dict[str, Any]:
    return {"감싼것": {"규정": _rule(**changes)}}


def _client(transport: FakeTransport) -> SchoolRuleClient:
    return SchoolRuleClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def test_parallel_addendum_lists_become_separate_rows() -> None:
    payload = _payload(
        조문내용="본문",
        부칙공포일자=["20250101", "20250301"],
        부칙공포번호=["제1호", "제2호"],
        부칙내용=["첫 부칙", "둘째 부칙"],
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    addenda = [row for row in rows if row["구분"] == "부칙"]
    assert [row["내용"] for row in addenda] == ["첫 부칙", "둘째 부칙"]
    assert [row["부칙공포일자"] for row in addenda] == ["20250101", "20250301"]
    assert [row["부칙공포번호"] for row in addenda] == ["제1호", "제2호"]


def test_empty_part_values_do_not_make_empty_rows() -> None:
    payload = _payload(
        조문내용="",
        부칙공포일자="",
        부칙공포번호="",
        부칙내용="",
        별표=[],
        개정문내용="",
        제개정이유내용="",
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["본문 없음"]


def test_container_fields_are_not_put_into_rows() -> None:
    payload = _payload(
        조문내용="본문",
        부칙={"부칙내용": "부칙 본문"},
        별표=[{"별표번호": "1", "별표제목": "표", "담당자명": "홍길동"}],
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["조문", "부칙", "별표"]
    assert "부칙" not in rows[0]
    assert "별표" not in rows[0]
    assert "홍길동" not in json.dumps(rows, ensure_ascii=False)
