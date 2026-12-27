"""조약 수집의 XML 오류·HTML 본문·빈 중복 필드 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect import client as collect
from automaticrest.collect.presets.law_treaty import TreatyClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _client(body: bytes) -> TreatyClient:
    """가짜 전송을 쓰는 클라이언트를 만든다."""
    return TreatyClient(
        "treaty-oc-1234567890",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )


def _json(payload: object) -> bytes:
    """가상 응답을 JSON 바이트로 만든다."""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_xml_error_with_http_200_is_access_denied() -> None:
    body = "<응답><result>실패</result><msg>인증 실패</msg></응답>".encode()
    with pytest.raises(collect.ApiError) as caught:
        _client(body).text(1)
    assert caught.value.code == "access-denied"


def test_html_tags_and_entities_in_text_are_cleaned() -> None:
    payload = {
        "x": {
            "조약번호": 1,
            "조약내용": "제1조<br/>가 &amp; 나&nbsp;다<p>제2조 <b>중요</b></p>",
        }
    }
    row = _client(_json(payload)).text(1)
    assert row["조약내용"] == "제1조\n가 & 나 다\n제2조 중요"
    assert row["본문상태"] == "있음"


def test_html_list_text_is_cleaned_item_by_item() -> None:
    payload = {"x": {"조약번호": 1, "조약내용": ["첫 줄<br>둘째 줄", "셋째 &lt;줄&gt;"]}}
    row = _client(_json(payload)).text(1)
    assert row["조약내용"] == ["첫 줄\n둘째 줄", "셋째 <줄>"]


def test_empty_duplicate_field_does_not_hide_filled_value() -> None:
    payload = {
        "조약기본정보": {"조약번호": 1, "비고": ""},
        "추가정보": {"비고": "실제 비고", "조약내용": "전문"},
    }
    row = _client(_json(payload)).text(1)
    assert row["비고"] == "실제 비고"


def test_filled_duplicate_field_is_not_erased_by_empty_value() -> None:
    payload = {
        "조약기본정보": {"조약번호": 1, "비고": "실제 비고"},
        "추가정보": {"비고": "null", "조약내용": "전문"},
    }
    row = _client(_json(payload)).text(1)
    assert row["비고"] == "실제 비고"


def test_number_and_string_duplicate_fields_agree() -> None:
    payload = {
        "조약기본정보": {"조약번호": 1},
        "추가정보": {"조약번호": "1", "조약내용": "전문"},
    }
    row = _client(_json(payload)).text(1)
    assert row["조약번호"] == 1


def test_picture_tags_are_kept_and_headings_become_lines() -> None:
    payload = {"x": {"조약번호": 1, "조약내용": "<h2>제1장</h2><p>식 <img src='f.gif'> 참고</p>"}}
    row = _client(_json(payload)).text(1)
    assert row["조약내용"] == "제1장\n\n식 <img src='f.gif'> 참고"
