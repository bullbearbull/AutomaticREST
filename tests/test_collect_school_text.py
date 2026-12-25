"""학교·공공기관 규정 본문 프리셋 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.school_text import (
    MissingSchoolRulesError,
    SchoolRuleClient,
    collect_school_texts,
)

KEY = "school-oc-secret-123"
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
    rule = _rule()
    rule.update(changes)
    return {"감싼것": {"규정": rule}}


def _client(transport: FakeTransport) -> SchoolRuleClient:
    return SchoolRuleClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_parts_are_in_order_with_common_columns_and_source() -> None:
    payload = _payload(
        조문내용=["제1조 본문", ["제2조 첫 줄", "제2조 둘째 줄"]],
        부칙공포일자="20250101",
        부칙공포번호="부칙-1",
        부칙내용="부칙 본문",
        별표=[
            {
                "별표키": "1",
                "별표번호": "2",
                "별표가지번호": "3",
                "별표구분": "서식",
                "별표제목": "신청서",
                "별표서식파일링크": "https://example.invalid/form",
            }
        ],
        개정문내용="개정문",
        제개정이유내용="이유",
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert [row["구분"] for row in rows] == ["조문", "조문", "부칙", "별표", "개정문", "제개정이유"]
    assert [row["순서"] for row in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[1]["내용"] == "제2조 첫 줄\n제2조 둘째 줄"
    assert rows[3]["번호"] == "2"
    assert rows[3]["가지번호"] == "3"
    assert rows[3]["제목"] == "신청서"
    assert rows[3]["파일링크"] == "https://example.invalid/form"
    assert all(row["출처"] == "법제처 국가법령정보센터" for row in rows)


def test_string_article_and_single_table_object_are_accepted() -> None:
    payload = _payload(
        조문내용="한 줄 조문",
        별표키="1",
        별표번호="2",
        별표제목="하나의 별표",
    )
    rows = _client(FakeTransport(_json(payload))).text("public", lid="200001")

    assert [row["구분"] for row in rows] == ["조문", "별표"]
    assert rows[0]["내용"] == "한 줄 조문"
    assert rows[1]["제목"] == "하나의 별표"


def test_rule_without_parts_has_one_placeholder_row() -> None:
    [row] = _client(FakeTransport(_json(_payload()))).text("pi", rule_id=1)

    assert row["구분"] == "본문 없음"
    assert row["순서"] == 1
    assert row["내용"] == ""


@pytest.mark.parametrize("shape", [123, {"content": "객체"}, ["정상", 3], [["정상", 3]]])
def test_wrong_article_shape_is_an_api_error(shape: object) -> None:
    with pytest.raises(ApiError):
        _client(FakeTransport(_json(_payload(조문내용=shape)))).text("school", rule_id=1)


def test_personal_fields_never_reach_rows_or_csv(tmp_path: Path) -> None:
    payload = _payload(조문내용="본문", 담당자명="홍길동", 전화번호="010-0000-0000")
    path = collect_school_texts(
        tmp_path,
        "school",
        [RULE_ID],
        oc=KEY,
        transport=FakeTransport(_json(payload)),
        limiter=RateLimiter(0.0),
    )
    text = path.read_text(encoding="utf-8-sig")

    assert "담당자명" not in text
    assert "전화번호" not in text
    assert "홍길동" not in text
    assert "010-0000-0000" not in text


def test_unknown_fields_null_cells_and_key_masking() -> None:
    payload = _payload(
        조문내용=f"본문 {KEY}",
        별표키="1",
        별표서식파일링크=f"https://example.invalid/{KEY}",
        담당자명="비공개",
        전화번호="비공개",
        알수없음=None,
    )
    rows = _client(FakeTransport(_json(payload))).text("school", rule_id=RULE_ID)

    assert rows[0]["알수없음"] == ""
    assert KEY not in json.dumps(rows, ensure_ascii=False)
    assert "비공개" not in json.dumps(rows, ensure_ascii=False)


def test_id_and_lid_are_mutually_exclusive_and_validated_before_request() -> None:
    transport = FakeTransport()
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text("school")
    with pytest.raises(ValueError):
        client.text("school", rule_id=1, lid=2)
    with pytest.raises(ValueError):
        client.text("school", rule_id=0)
    with pytest.raises(ValueError):
        client.text("other", rule_id=1)
    assert transport.urls == []


def test_request_uses_id_or_lid_parameter() -> None:
    by_id = FakeTransport(_json(_payload()))
    _client(by_id).text("school", rule_id=RULE_ID)
    assert _query(by_id.urls[0])["ID"] == [RULE_ID]
    assert "LID" not in _query(by_id.urls[0])

    by_lid = FakeTransport(_json(_payload()))
    _client(by_lid).text("school", lid="200001")
    assert _query(by_lid.urls[0])["LID"] == ["200001"]
    assert "ID" not in _query(by_lid.urls[0])


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html></html>"),
        (200, b"{}"),
        _json({"result": "error", "msg": f"bad {KEY}"}),
    ],
)
def test_bad_answers_are_api_errors_and_mask_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport(response)).text("school", rule_id=1)
    assert KEY not in str(caught.value)


def test_collect_deduplicates_and_writes_target_filename(tmp_path: Path) -> None:
    transport = FakeTransport(_json(_payload(조문내용="본문")))
    path = collect_school_texts(
        tmp_path,
        "school",
        [RULE_ID, RULE_ID],
        oc=KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )

    assert path.name == "school_texts.csv"
    assert len(transport.urls) == 1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["구분"] == "조문"


def test_collect_continues_after_an_unknown_item_and_reports_missing(tmp_path: Path) -> None:
    transport = FakeTransport(
        _json({}),
        _json(_payload(조문내용="둘째 본문")),
    )
    with pytest.raises(MissingSchoolRulesError) as caught:
        collect_school_texts(
            tmp_path,
            "school",
            [1, 2],
            oc=KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )

    assert caught.value.missing == ("1",)
    assert len(transport.urls) == 2
    path = tmp_path / "school_texts.csv"
    assert path.is_file()
    assert "둘째 본문" in path.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("ids", [[], [0], [True], ["abc"], "1"])
def test_wrong_id_lists_stop_before_request(ids: object, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_school_texts(
            tmp_path,
            "school",
            ids,  # type: ignore[arg-type]
            oc=KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
