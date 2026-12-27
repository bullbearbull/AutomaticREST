"""조문 변경 이력 7차 점검 회귀 테스트 — 가짜 전송만 사용한다."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_article_history import ArticleHistoryClient

KEY = "history-round7-oc"


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 요청 주소를 모은다."""

    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        return self._responses.pop(0)


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _law(**changes: Any) -> dict[str, Any]:
    law: dict[str, Any] = {
        "법령ID": "123456",
        "법령명한글": "가상법",
        "법령일련번호": "4321",
        "공포일자": "20250101",
        "공포번호": "제1호",
        "제개정구분명": "일부개정",
        "소관부처명": "가상부",
        "소관부처코드": "100001",
        "법령구분명": "법률",
        "시행일자": "20260101",
    }
    law.update(changes)
    return law


def _article(**changes: Any) -> dict[str, Any]:
    article: dict[str, Any] = {
        "조문번호": "001002",
        "변경사유": "문구 개정",
        "조문링크": "https://example.invalid/article",
        "조문변경이력상세링크": "https://example.invalid/detail",
        "조문개정일": "20251201",
        "조문시행일": "20260101",
    }
    article.update(changes)
    return article


def _page(rows: object, total: int | str, page: int = 1) -> dict[str, Any]:
    return {"LawSearch": {"target": "lsJoHstInf", "totalCnt": total, "page": page, "law": rows}}


def _client(transport: FakeTransport) -> ArticleHistoryClient:
    return ArticleHistoryClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_xml_access_error_on_http_200_is_access_denied() -> None:
    body = (
        "<Response><result>가상 검증 실패</result><msg>가상 주소를 등록해 주세요.</msg></Response>"
    ).encode()
    with pytest.raises(ApiError) as info:
        _client(FakeTransport((200, body))).article("123456", "제5조")
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "가상 검증 실패" in info.value.message
    assert "가상 주소를 등록해 주세요." in info.value.message
    assert KEY not in str(info.value)


def test_nested_json_access_error_on_http_200_is_access_denied() -> None:
    payload = {
        "Response": {
            "result": "가상 검증 실패",
            "msg": "가상 주소를 등록해 주세요.",
        }
    }
    response = 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with pytest.raises(ApiError) as info:
        _client(FakeTransport(response)).article("123456", "제5조")
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert "가상 검증 실패" in info.value.message
    assert "가상 주소를 등록해 주세요." in info.value.message


def test_html_error_page_on_http_200_is_access_denied() -> None:
    body = (
        "<!DOCTYPE html><html><head><title>국가법령정보 공동활용</title></head>"
        '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
    ).encode()
    with pytest.raises(ApiError) as info:
        _client(FakeTransport((200, body))).article("123456", "제5조")
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert info.value.message
    assert KEY not in str(info.value)


@pytest.mark.parametrize(
    ("article", "branch", "expected"),
    [
        ("5", 0, "000500"),
        ("10", 2, "001002"),
        ("001002", 0, "001002"),
        ("003800", 0, "003800"),
    ],
)
def test_plain_and_six_digit_article_codes_are_sent_as_jo(
    article: str, branch: int, expected: str
) -> None:
    transport = FakeTransport(_json(_page([], 0)))
    assert _client(transport).article("123456", article, branch) == []
    assert _query(transport.urls[0])["JO"] == [expected]


def test_removed_article_number_leaves_article_and_branch_blank() -> None:
    payload = _page({**_law(), **_article(조문번호="000000", 변경사유="삭제")}, 1)
    [row] = _client(FakeTransport(_json(payload))).article("123456", "제5조")
    assert row["조문번호"] == "000000"
    assert row["조"] == ""
    assert row["가지"] == ""


def test_single_law_and_article_objects_keep_law_fields_and_branch() -> None:
    payload = {
        "LawSearch": {
            "target": "lsJoHstInf",
            "totalCnt": "1",
            "law": {"법령정보": _law(), "조문정보": {"jo": _article(조문번호="001002")}},
        }
    }
    [row] = _client(FakeTransport(_json(payload))).article("123456", "제10조의2")
    assert row["법령명한글"] == "가상법"
    assert row["조문번호"] == "001002"
    assert (row["조"], row["가지"]) == (10, 2)
    assert "법령정보" not in row


@pytest.mark.parametrize("empty", ["", {}, [], None])
def test_law_version_without_an_article_gives_no_article_row(empty: object) -> None:
    payload = _page({"법령정보": _law(), "조문정보": empty}, 1)
    assert _client(FakeTransport(_json(payload))).article("123456", "제5조") == []


def test_article_reads_next_page_when_first_page_has_no_changed_article() -> None:
    empty_versions = [
        {"법령정보": _law(법령일련번호=str(1000 + number)), "조문정보": ""} for number in range(100)
    ]
    changed = {
        "법령정보": _law(법령일련번호="2000"),
        "조문정보": {"jo": _article(조문번호="001002")},
    }
    transport = FakeTransport(
        _json(_page(empty_versions, 101, 1)),
        _json(_page(changed, 101, 2)),
    )
    rows = _client(transport).article("123456", "제10조의2")
    assert [row["법령일련번호"] for row in rows] == ["2000"]
    assert rows[0]["조문번호"] == "001002"
    assert rows[0]["법령ID"] == "123456"
    assert len(transport.urls) == 2


def test_changed_reads_articles_inside_law_wrappers_and_keeps_law_only_row() -> None:
    first = {
        "법령정보": _law(법령ID="123456", 법령명한글="가상법"),
        "조문정보": {"jo": [_article(조문번호="001002"), _article(조문번호="000700")]},
    }
    second = {
        "법령정보": _law(법령ID="654321", 법령명한글="라마법"),
        "조문정보": "",
    }
    transport = FakeTransport(_json(_page([first, second], 2)))
    rows = _client(transport).changed("20250101", "20250131")
    assert [row["조문번호"] for row in rows] == ["001002", "000700", ""]
    assert [row["법령ID"] for row in rows] == ["123456", "123456", "654321"]
    assert rows[2]["법령명한글"] == "라마법"
    assert (rows[0]["조"], rows[0]["가지"]) == (10, 2)
    assert "법령정보" not in rows[0]
    assert "법령정보" not in rows[2]
    assert _query(transport.urls[0])["display"] == ["100"]
