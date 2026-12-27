"""한 시행령에 시행규칙이 여럿일 때의 법령명과 HTTP 200 오류 문서를 확인하는 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect import client as collect
from automaticrest.collect.client import ApiError
from automaticrest.collect.presets.law_three import LawThreeClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _article(number: str, **changes: Any) -> dict[str, Any]:
    return {"조번호": number, "조가지번호": "00", "조제목": "", "조내용": "", **changes}


def _payload(laws: object) -> dict[str, Any]:
    return {
        "LspttnThdCmpLawXService": {
            "기본정보": {
                "법령ID": "001234",
                "법령일련번호": "0001",
                "법령명": "가나다법",
                "시행일자": "20260101",
                "삼단비교존재여부": "Y",
            },
            "위임조문삼단비교": {"법률조문": laws},
        }
    }


def _client(*responses: tuple[int, bytes]) -> LawThreeClient:
    return LawThreeClient(
        "fake-three-oc",
        transport=FakeTransport(responses),
        limiter=collect.RateLimiter(0.0),
    )


def _rows(laws: object) -> list[dict[str, Any]]:
    body = json.dumps(_payload(laws), ensure_ascii=False).encode("utf-8")
    return _client((200, body)).links("001234")


def test_rows_after_the_first_keep_the_decree_law_name() -> None:
    """시행령 하나에 시행규칙이 여럿이면 뒤따르는 행의 시행령조문.법령명이 빈 글자로 온다."""
    laws = [
        _article(
            "0030",
            조제목="제30조(도시ㆍ군관리계획의 결정)",
            시행령조문=_article("0025", 법령명="가나다법 시행령"),
            시행규칙조문=_article("0003", 법령명="가나다법 시행규칙"),
        ),
        _article(
            "0030",
            조제목="제30조(도시ㆍ군관리계획의 결정)",
            시행령조문=_article("0025", 법령명=""),
            시행규칙조문=_article("0002", 조가지번호="03", 법령명="가나다법 시행규칙"),
        ),
        _article(
            "0030",
            조제목="제30조(도시ㆍ군관리계획의 결정)",
            시행령조문=_article("0025", 법령명=""),
            시행규칙조문=_article("0045", 법령명="라마바법 시행규칙"),
        ),
        # 다른 법률 조문의 빈 법령명은 앞 조문의 이름을 물려받지 않는다.
        _article(
            "0031",
            시행령조문=_article("0026", 법령명=""),
            시행규칙조문=_article("0046", 법령명="가나다법 시행규칙"),
        ),
    ]

    rows = _rows(laws)

    assert [row["하위구분"] for row in rows] == [
        "시행령",
        "시행규칙",
        "시행령",
        "시행규칙",
        "시행령",
        "시행규칙",
        "시행령",
        "시행규칙",
    ]
    assert [row["하위법령명"] for row in rows if row["하위구분"] == "시행령"] == [
        "가나다법 시행령",
        "가나다법 시행령",
        "가나다법 시행령",
        "",
    ]
    assert [row["하위법령명"] for row in rows if row["하위구분"] == "시행규칙"] == [
        "가나다법 시행규칙",
        "가나다법 시행규칙",
        "라마바법 시행규칙",
        "가나다법 시행규칙",
    ]


def test_rows_after_the_first_carry_the_name_over_several_rows() -> None:
    """빈 법령명이 여러 행 이어져도 처음 나온 같은 시행령 조문의 이름을 끝까지 쓴다."""
    laws = [
        _article(
            "0012",
            시행령조문=_article("0012", 법령명="가나다법 시행령"),
            시행규칙조문=_article("0006", 조가지번호="05", 법령명="가나다법 시행규칙"),
        ),
        _article(
            "0012",
            시행령조문=_article("0012", 법령명=""),
            시행규칙조문=_article("0007", 법령명="가나다법 시행규칙"),
        ),
        _article(
            "0012",
            시행령조문=_article("0012", 법령명=""),
            시행규칙조문=_article("0006", 조가지번호="04", 법령명="가나다법 시행규칙"),
        ),
        _article(
            "0012",
            시행령조문=_article("0012", 법령명=""),
            시행규칙조문=_article("0006", 조가지번호="03", 법령명="가나다법 시행규칙"),
        ),
    ]

    rows = _rows(laws)

    assert [row["하위법령명"] for row in rows if row["하위구분"] == "시행령"] == [
        "가나다법 시행령",
        "가나다법 시행령",
        "가나다법 시행령",
        "가나다법 시행령",
    ]


def test_an_xml_error_envelope_on_http_200_is_access_denied() -> None:
    """법제처가 HTTP 200으로 보낸 XML 오류 봉투가 해석 불가 오류로 바뀐다."""
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<result>사용자 정보 검증에 실패하였습니다.</result>"
        "<msg>등록된 서버 정보를 확인해 주세요.</msg>"
        "</Response>"
    ).encode()

    with pytest.raises(ApiError) as exc:
        _client((200, body)).links("001234")

    assert exc.value.code == "access-denied"
    assert exc.value.status == 200
