"""법령 판 목록·전문 수집의 여덟 번째 수정 테스트 — 지어낸 법령만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_versions import LawVersionClient

OC = "versions-round8-oc"
LAW_ID = "010513"
MST = "166520"
EF_YD = "20200101"


class FakeTransport:
    """준비한 응답을 순서대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> LawVersionClient:
    return LawVersionClient(OC, transport=transport, limiter=RateLimiter(0.0))


def test_versions_accepts_padded_serial_and_effective_date() -> None:
    """법령일련번호와 시행일자 앞뒤 공백이 있어도 판 목록으로 읽는다."""
    body = {
        "LawSearch": {
            "totalCnt": "1",
            "page": "1",
            "law": [
                {
                    "법령일련번호": f" {MST} ",
                    "법령ID": LAW_ID,
                    "시행일자": f" {EF_YD} ",
                    "공포일자": "20191201",
                    "공포번호": "100",
                    "법령명한글": "가상법",
                }
            ],
        }
    }
    rows = _client(
        FakeTransport([(200, json.dumps(body, ensure_ascii=False).encode("utf-8"))])
    ).versions(LAW_ID)
    assert [(row["법령일련번호"], row["시행일자"]) for row in rows] == [(MST, EF_YD)]


def test_text_accepts_padded_effective_and_promulgated_dates() -> None:
    """전문 응답의 시행일자와 공포일자 앞뒤 공백이 있어도 같은 판으로 받는다."""
    body = {
        "법령": {
            "법령키": "K1",
            "법령일련번호": f" {MST} ",
            "기본정보": {
                "법령ID": LAW_ID,
                "법령명_한글": "가상법",
                "공포일자": " 20191201 ",
                "공포번호": "100",
                "시행일자": f" {EF_YD} ",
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
    rows = _client(
        FakeTransport([(200, json.dumps(body, ensure_ascii=False).encode("utf-8"))])
    ).text(MST, EF_YD, pub_date="20191201")
    assert len(rows) == 1
    assert rows[0]["법령일련번호"] == MST
    assert rows[0]["시행일자"] == EF_YD
    assert rows[0]["공포일자"] == "20191201"


def test_non_200_nested_response_error_keeps_message() -> None:
    """HTTP 오류 응답의 중첩 Response 오류 문구를 버리지 않는다."""
    body = json.dumps(
        {
            "Response": {
                "result": "사용자 정보 검증에 실패하였습니다.",
                "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")
    with pytest.raises(ApiError) as versions_info:
        _client(FakeTransport([(503, body)])).versions(LAW_ID)
    assert versions_info.value.status == 503
    assert "사용자 정보 검증에 실패하였습니다." in versions_info.value.message

    with pytest.raises(ApiError) as text_info:
        _client(FakeTransport([(503, body)])).text(MST, EF_YD)
    assert text_info.value.status == 503
    assert "사용자 정보 검증에 실패하였습니다." in text_info.value.message
