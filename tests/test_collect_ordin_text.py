"""자치법규 본문 수집 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.ordin_text import OrdinTextClient, collect_ordin_texts

KEY = "ordin-oc-secret-123"


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 요청 주소를 모은다."""

    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode()


def _payload(parts: object, **changes: object) -> dict[str, Any]:
    ordinance = {
        "자치법규ID": "100",
        "자치법규일련번호": "1234567",
        "공포일자": "20260101",
        "공포번호": "1",
        "자치법규명": "가상 조례",
        "시행일자": "20260701",
        "자치법규종류": "C0001",
        "지자체기관명": "가상시",
        "자치법규발의종류": "의원발의",
        "담당부서명": "가상부서",
        "제개정정보": "제정",
        "전화번호": "02-000",
        "개정문내용": "생략",
        "제개정이유내용": "생략",
        "남는필드": "남는다",
        **changes,
    }
    return {"아무거나": {"깊은곳": [{"법규": ordinance, "글": parts}]}}


def _client(transport: FakeTransport) -> OrdinTextClient:
    return OrdinTextClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_rows_keep_order_columns_and_original_numbers() -> None:
    parts = [
        {"조문번호": "0000", "조문여부": "N", "조제목": "장 제목", "조내용": "머리"},
        {
            "조문번호": "000100",
            "조문여부": "Y",
            "조제목": "조 제목",
            "조내용": ["첫 줄", f"둘째 줄 {KEY}"],
        },
        {
            "부칙공포일자": "20260101",
            "부칙공포번호": "2",
            "부칙내용": [["부칙 첫 줄"], ["부칙 둘째 줄"]],
        },
        {"별표번호": "1", "별표가지번호": "2", "별표제목": "별표 제목", "별표내용": "별표 내용"},
    ]
    transport = FakeTransport(_json(_payload(parts, 시행일자=None)))
    rows = _client(transport).text(mst="1234567")
    assert [row["구분"] for row in rows] == ["제목", "조", "부칙", "별표"]
    assert [row["순서"] for row in rows] == [1, 2, 3, 4]
    assert rows[1]["번호"] == "000100"
    assert rows[1]["내용"] == "첫 줄\n둘째 줄 ****"
    assert rows[0]["시행일자"] == ""
    assert rows[2]["내용"] == "부칙 첫 줄\n부칙 둘째 줄"
    assert rows[3]["가지번호"] == "2"
    assert all(row["출처"] == "법제처 국가법령정보센터" for row in rows)
    assert rows[0]["자치법규종류명"] == "조례"
    assert rows[0]["남는필드"] == "남는다"
    assert "전화번호" not in rows[0]
    assert "개정문내용" not in rows[0]
    assert "제개정이유내용" not in rows[0]
    assert _query(transport.urls[0]) == {
        "OC": [KEY],
        "target": ["ordin"],
        "MST": ["1234567"],
        "type": ["JSON"],
    }


def test_articles_come_before_the_addenda_and_keep_one_number() -> None:
    parts = [
        {"부칙공포일자": "20260101", "부칙공포번호": "00031", "부칙내용": "부칙"},
        {"조문번호": ["000100", "000100"], "조문여부": "Y", "조제목": "목적", "조내용": "본문"},
        {"조문번호": ["000200", "000200"], "조문여부": "Y", "조제목": "정의", "조내용": "본문"},
    ]
    rows = _client(FakeTransport(_json(_payload(parts)))).text(id=1)
    assert [(row["순서"], row["구분"], row["번호"]) for row in rows] == [
        (1, "조", "000100"),
        (2, "조", "000200"),
        (3, "부칙", "00031"),
    ]


def test_id_works_and_a_single_object_is_one_part() -> None:
    transport = FakeTransport(
        _json(_payload({"조문번호": "1", "조문여부": "Y", "조내용": "본문"}, 자치법규종류="C9999"))
    )
    rows = _client(transport).text(id=100)
    assert len(rows) == 1
    assert rows[0]["자치법규종류명"] == ""
    assert _query(transport.urls[0])["ID"] == ["100"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("가", "가"), (["가", "나"], "가\n나"), ([["가"], ["나", "다"]], "가\n나\n다")],
)
def test_text_shapes_are_joined(value: object, expected: str) -> None:
    transport = FakeTransport(_json(_payload({"조문번호": "1", "조문여부": "Y", "조내용": value})))
    assert _client(transport).text(mst=1)[0]["내용"] == expected


@pytest.mark.parametrize("value", [1, [["가"], 1], {"가": "나"}])
def test_other_text_shapes_are_errors(value: object) -> None:
    transport = FakeTransport(_json(_payload({"조문번호": "1", "조문여부": "Y", "조내용": value})))
    with pytest.raises(ApiError) as caught:
        _client(transport).text(mst=1)
    assert caught.value.code == "invalid-response"


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html></html>"),
        (200, b"[]"),
        (200, b"{}"),
        (200, json.dumps({"result": "error", "msg": KEY}).encode()),
    ],
)
def test_bad_answers_are_errors_and_mask_the_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as caught:
        _client(FakeTransport(response)).text(mst=1)
    assert KEY not in str(caught.value)


def test_collect_deduplicates_and_writes_csv(tmp_path: Path) -> None:
    part = {"조문번호": "1", "조문여부": "Y", "조내용": "본문"}
    transport = FakeTransport(_json(_payload(part)), _json(_payload(part)))
    path = collect_ordin_texts(
        tmp_path, ["1", "1", 2], oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert path.name == "ordin_texts.csv"
    assert len(transport.urls) == 2
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.DictReader(stream))) == 2


@pytest.mark.parametrize("values", [[], [""], ["abc"], [True], "123"])
def test_wrong_lists_stop_before_any_request(values: Any) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_ordin_texts(
            Path("unused"), values, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        )
    assert transport.urls == []
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text()
    with pytest.raises(ValueError):
        client.text(mst=1, id=2)


def test_other_fields_of_a_part_are_kept() -> None:
    parts = [
        {"조문번호": "1", "조문여부": "Y", "조내용": "본문", "남는조문필드": "가"},
        {"부칙공포일자": "20260101", "부칙공포번호": "2", "부칙내용": "부칙"},
        {"별표번호": "1", "별표구분": "별표", "별표첨부파일명": "a.hwp", "별표내용": "표"},
    ]
    rows = _client(FakeTransport(_json(_payload(parts)))).text(mst=1)
    assert rows[0]["남는조문필드"] == "가"
    assert rows[1]["부칙공포일자"] == "20260101"
    assert (rows[2]["별표구분"], rows[2]["별표첨부파일명"]) == ("별표", "a.hwp")
    assert "조문번호" not in rows[0]
