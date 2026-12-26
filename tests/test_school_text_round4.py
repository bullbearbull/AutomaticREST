"""학교·공공기관 규정 본문 4차 회귀 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.school_text import SchoolRuleClient, collect_school_texts

KEY = "round4-school-oc-1234"
RULE_ID = "2200000099999"
XML_ERROR = (
    "<Response>"
    "<result>사용자 정보 검증에 실패하였습니다.</result>"
    "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
    "</Response>"
).encode()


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
        "행정규칙명": "라마바대학교 학칙",
        "행정규칙종류": "학칙",
        "행정규칙종류코드": "100",
        "발령일자": "20250301",
        "발령번호": "제3호",
        "제개정구분명": "개정",
        "제개정구분코드": "200",
        "조문형식여부": "Y",
        "행정규칙ID": "300001",
        "소관부처명": "교육부",
        "소관부처코드": "100000",
        "담당부서기관코드": "100002",
        "담당부서기관명": "라마바과",
        "현행여부": "Y",
        "생성일자": "20250301",
    }
    rule.update(changes)
    return rule


def _payload(**changes: Any) -> dict[str, Any]:
    rule = _rule()
    rule.update(changes)
    return {"감싼것": {"규정": rule}}


def _client(transport: FakeTransport) -> SchoolRuleClient:
    return SchoolRuleClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def test_xml_access_denied_envelope_on_http_200() -> None:
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport((200, XML_ERROR))).text("school", rule_id=RULE_ID)

    assert caught.value.code == "access-denied"
    assert caught.value.status == 200
    assert "사용자 정보 검증에 실패하였습니다." in caught.value.message
    assert "IP주소" in caught.value.message


def test_collect_does_not_hide_xml_access_denied_as_missing(tmp_path: Path) -> None:
    with pytest.raises(ApiError) as caught:
        collect_school_texts(
            tmp_path,
            "school",
            [1],
            oc=KEY,
            transport=FakeTransport((200, XML_ERROR)),
            limiter=RateLimiter(0.0),
        )

    assert caught.value.code == "access-denied"
    assert not (tmp_path / "school_texts.csv").exists()


def test_side_by_side_addendum_lists_give_one_row_each() -> None:
    payload = {
        "AdmRulService": {
            "행정규칙기본정보": _rule(),
            "조문내용": ["제1장 총칙", "제1조(목적) 이 학칙은 본문이다.", "제2조(정의)"],
            "부칙": {
                "부칙공포일자": ["20240301", "20250301"],
                "부칙공포번호": ["제1호", "제2호"],
                "부칙내용": [["부칙 첫째 줄", "부칙 둘째 줄"], "부칙 둘째"],
            },
        }
    }
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["조문", "조문", "조문", "부칙", "부칙"]
    assert [(row["부칙공포일자"], row["부칙공포번호"], row["내용"]) for row in rows[3:]] == [
        ("20240301", "제1호", "부칙 첫째 줄\n부칙 둘째 줄"),
        ("20250301", "제2호", "부칙 둘째"),
    ]


def test_addendum_without_a_number_does_not_take_another_number() -> None:
    payload = {
        "AdmRulService": {
            "행정규칙기본정보": _rule(),
            "부칙": [
                {"부칙공포일자": "20240301", "부칙내용": "번호 없는 부칙"},
                {
                    "부칙공포일자": "20250301",
                    "부칙공포번호": "제2호",
                    "부칙내용": "둘째 부칙",
                },
            ],
        }
    }
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [(row["부칙공포번호"], row["내용"]) for row in rows] == [
        ("", "번호 없는 부칙"),
        ("제2호", "둘째 부칙"),
    ]


@pytest.mark.parametrize(
    "empty",
    ["", [], {}, None, {"별표단위": []}, {"별표단위": ""}, {"별표단위": None}],
)
def test_empty_attached_table_containers_add_no_table_rows(empty: object) -> None:
    rows = _client(FakeTransport(_json(_payload(조문내용="본문", 별표=empty)))).text(
        "school", rule_id=RULE_ID
    )

    assert [row["구분"] for row in rows] == ["조문"]
    assert "별표" not in rows[0]


def test_empty_part_fields_give_one_placeholder_row() -> None:
    payload = _payload(
        조문내용="",
        부칙공포일자="",
        부칙공포번호="",
        부칙내용="",
        별표="",
        개정문내용="",
        제개정이유내용="",
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["본문 없음"]


def test_nested_part_containers_are_not_copied_into_every_row() -> None:
    payload = _payload(
        조문내용=["제1조 본문"],
        부칙={"부칙공포일자": "20240301", "부칙공포번호": "제1호", "부칙내용": "부칙 본문"},
        별표=[{"별표번호": "1", "별표제목": "신청서"}],
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["조문", "부칙", "별표"]
    assert all("부칙" not in row and "별표" not in row for row in rows)
