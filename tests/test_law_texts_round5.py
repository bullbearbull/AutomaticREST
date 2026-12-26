"""국가법령정보 법령·판례 본문 프리셋의 후속 버그 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_text import LawTextClient
from automaticrest.collect.presets.prec_text import PrecTextClient

TEST_OC = "fake-text-oc-1234567890"


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _law_client(transport: FakeTransport) -> LawTextClient:
    return LawTextClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def _prec_client(transport: FakeTransport) -> PrecTextClient:
    return PrecTextClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


ERROR_RESPONSES = [
    json.dumps(
        {"Response": {"result": "가상 검증 실패", "msg": "가상 서버 안내"}},
        ensure_ascii=False,
    ).encode("utf-8"),
    (
        '<?xml version="1.0" encoding="utf-8"?><Response>'
        "<result>가상 검증 실패</result><msg>가상 서버 안내</msg></Response>"
    ).encode(),
    (
        "<!DOCTYPE html><html><head><title>가상 공동활용</title></head>"
        '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
    ).encode(),
]


@pytest.mark.parametrize("body", ERROR_RESPONSES)
def test_law_text_http_200_error_answers_are_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 오류 응답은 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as info:
        _law_client(FakeTransport([(200, body)])).text("001234")
    assert info.value.code == "access-denied"
    assert info.value.status == 200


@pytest.mark.parametrize("body", ERROR_RESPONSES)
def test_prec_text_http_200_error_answers_are_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 오류 응답은 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as info:
        _prec_client(FakeTransport([(200, body)])).text("615819")
    assert info.value.code == "access-denied"
    assert info.value.status == 200
    assert TEST_OC not in str(info.value)


def test_law_text_drops_html_tags_and_turns_breaks_into_lines() -> None:
    """긴 글 안의 HTML 태그와 줄바꿈 표기를 글로 다듬는다."""
    payload: dict[str, Any] = {
        "법령": {
            "기본정보": {"법령ID": "001234", "법령명_한글": "가상법"},
            "조문": {
                "조문단위": [
                    {
                        "조문번호": "1",
                        "조문여부": "조문",
                        "조문내용": "제1조<br/>제1항&nbsp;본문",
                        "조문참고자료": "[개정 <가상 2024.1.1.>]",
                    }
                ]
            },
            "부칙": {"부칙단위": [{"부칙내용": "부칙 <제12345호><br/>이 법은 시행한다."}]},
        }
    }
    rows = _law_client(FakeTransport([_json(payload)])).text("001234")
    assert rows[0]["내용"] == "제1조\n제1항 본문"
    assert rows[0]["조문참고자료"] == "[개정 <가상 2024.1.1.>]"
    assert rows[1]["내용"] == "부칙 <제12345호>\n이 법은 시행한다."


def test_law_text_keeps_pictures_that_stand_for_formulas_and_signs() -> None:
    """그림으로만 온 계산식과 기호는 지우지 않고 받은 그대로 둔다."""
    link = "https://example.test/flDownload.do?flSeq="
    formula = f'다음의 계산식에 따른다.<img src="{link}1"  alt="img1" >\n</img>'
    sign = f'5. <img src="{link}2"  alt="img2" ></img>표를 하지 아니하고 문자를 기입한 것'
    payload = {
        "법령": {
            "기본정보": {"법령ID": "001234", "법령명_한글": "가상법"},
            "조문": {
                "조문단위": [
                    {"조문번호": "1", "조문여부": "조문", "조문내용": formula},
                    {"조문번호": "2", "조문여부": "조문", "조문내용": sign},
                ]
            },
        }
    }
    rows = _law_client(FakeTransport([_json(payload)])).text("001234")
    assert [row["내용"] for row in rows] == [formula, sign]


def test_prec_text_drops_html_tags_and_turns_breaks_into_lines() -> None:
    """판례 글 안의 HTML 태그와 줄바꿈 표기를 글로 다듬는다."""
    payload = {
        "PrecService": {
            "판례정보일련번호": 123456,
            "사건명": "가상사건",
            "판시사항": "첫 줄<br/>둘째 줄&nbsp;끝",
            "판결요지": '<b>요지</b> <img id="1"></img>본문',
            "참조조문": "가상법 <개정 2024.1.1.>",
            "판례내용": "<p>본문</p>",
        }
    }
    row = _prec_client(FakeTransport([_json(payload)])).text("123456")
    assert row["판시사항"] == "첫 줄\n둘째 줄 끝"
    assert row["판결요지"] == '요지 <img id="1"></img>본문'
    assert row["참조조문"] == "가상법 <개정 2024.1.1.>"
    assert row["판례내용"] == "본문"


def test_prec_text_xml_notice_is_a_row_without_text() -> None:
    """XML로 온 없는 판례 안내는 오류가 아니라 본문 없는 행이다."""
    body = (
        '<?xml version="1.0" encoding="utf-8"?><Law>'
        "일치하는 판례가 없습니다.  판례명을 확인하여 주십시오.</Law>"
    ).encode()
    row = _prec_client(FakeTransport([(200, body)])).text("615819")
    assert row["판례정보일련번호"] == "615819"
    assert row["본문상태"] == "없음"
    assert row["판례내용"] == row["사건명"] == ""
