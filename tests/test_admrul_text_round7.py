"""행정규칙 본문 수집의 빈 부분·오류 봉투·번호 목록 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.admrul_text import (
    NO_BODY,
    AdmrulTextClient,
    collect_admrul_texts,
)

OC = "round7-admrul-oc-1234567890"
RULE_ID = 2100000099999


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self._responses.pop(0)


def _client(payload: object) -> AdmrulTextClient:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return AdmrulTextClient(OC, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0))


def _rule(**overrides: object) -> dict[str, Any]:
    """지어낸 행정규칙 객체를 만든다."""
    rule: dict[str, Any] = {
        "행정규칙일련번호": RULE_ID,
        "행정규칙명": "가나다 가상 운영규정",
        "조문형식여부": "N",
    }
    rule.update(overrides)
    return {"AdmRulService": {"행정규칙": rule}}


def test_empty_part_fields_give_a_no_body_row() -> None:
    payload = _rule(
        조문내용=["", []],
        부칙={"부칙공포일자": "", "부칙공포번호": "", "부칙내용": ""},
        별표=[{"별표번호": "", "별표가지번호": "", "별표제목": "", "별표내용": ""}],
        첨부파일=[{"첨부파일명": "", "첨부파일링크": ""}],
    )
    rows = _client(payload).text(RULE_ID)
    assert [row["구분"] for row in rows] == [NO_BODY]


def test_empty_items_beside_real_parts_are_skipped() -> None:
    payload = _rule(
        조문내용=["", "본문 첫 줄", []],
        부칙=[{}, {"부칙공포번호": "제2026-9호", "부칙내용": "부칙 본문"}],
        첨부파일=[None, {"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/a"}],
    )
    rows = _client(payload).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["조문", "부칙", "첨부파일"]
    assert rows[0]["내용"] == "본문 첫 줄"
    assert [row["순서"] for row in rows] == [1, 2, 3]


def test_byeopyo_with_only_a_pdf_link_gives_a_row() -> None:
    payload = _rule(별표=[{"별표서식PDF파일링크": "http://example.law/form.pdf"}])
    rows = _client(payload).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["별표"]
    assert rows[0]["별표서식PDF파일링크"] == "http://example.law/form.pdf"


def test_nested_json_error_envelope_is_access_denied() -> None:
    payload = {
        "Response": {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "서버장비의 IP주소를 등록해 주세요.",
        }
    }
    with pytest.raises(ApiError) as caught:
        _client(payload).text(RULE_ID)
    assert caught.value.code == "access-denied"
    assert "IP주소를 등록해 주세요." in caught.value.message


def test_collect_rejects_a_single_id_string(tmp_path: Path) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_admrul_texts(
            tmp_path,
            "1234567",
            oc=OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []


def test_whitespace_only_article_text_is_not_a_row() -> None:
    client = _client(_rule(조문내용=["", " ", "본문"]))
    rows = client.text(RULE_ID)
    assert [row["내용"] for row in rows if row["구분"] == "조문"] == ["본문"]
