"""위임법령 조회의 후보 수와 HTTP 200 오류 응답 회귀 테스트."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect import client as collect
from automaticrest.collect.client import ApiError
from automaticrest.collect.presets.law_delegated import LawDelegatedClient

OC = "round7-delegated-oc"
LAW = {"법령ID": "001234", "법령명": "가나다법"}


class FakeTransport:
    """준비한 응답 하나만 돌려준다."""

    def __init__(self, body: object, *, status: int = 200) -> None:
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self.status, self.body


def _client(transport: FakeTransport) -> LawDelegatedClient:
    return LawDelegatedClient(OC, transport=transport, limiter=collect.RateLimiter(0.0))


def _answer(link: dict[str, object]) -> dict[str, object]:
    unit = {"조정보": {"조문번호": "1"}, "위임정보": link}
    return {"lsDelegated": {"법령": {"법령정보": LAW, "위임조문정보": unit}}}


@pytest.mark.parametrize(
    "family, number, title, part",
    [
        ("위임행정규칙", "위임행정규칙일련번호", "위임행정규칙제목", "위임행정규칙조문정보"),
        ("위임자치법규", "위임자치법규일련번호", "위임자치법규제목", "위임자치법규조문정보"),
        ("위임규정", "위임규정일련번호", "위임규정제목", "위임규정조문정보"),
        ("조약", "조약일련번호", "조약제목", "조약조문정보"),
    ],
)
def test_candidate_count_survives_split_rule_parts(
    family: str, number: str, title: str, part: str
) -> None:
    """위임법령이 아닌 쪽도 후보 목록과 조문 목록을 나누면 후보 수를 지킨다."""
    link: dict[str, object] = {
        "위임구분": family,
        number: ["777", "888"],
        title: ["가나다", "라마바"],
        part: [{"링크텍스트": "앞"}, {"링크텍스트": "뒤"}],
    }
    rows = _client(FakeTransport(_answer(link))).links("001234")
    assert [row["위임법령후보수"] for row in rows] == [2, 2]
    assert [row["링크텍스트"] for row in rows] == ["앞", "뒤"]
    assert {row[title] for row in rows} == {"가나다 | 라마바"}
    assert {row[number] for row in rows} == {"777 | 888"}


@pytest.mark.parametrize(
    "body",
    [
        (
            b'<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
            b"<result>bad key</result><msg>register server</msg>\n</Response>"
        ),
        json.dumps({"Response": {"result": "bad key", "msg": "register server"}}).encode(),
    ],
)
def test_http_200_error_envelope_is_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 XML·겹친 JSON 인증 오류 봉투를 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as error:
        _client(FakeTransport(body)).links("001234")
    assert error.value.code == "access-denied"
    assert error.value.status == 200
    assert "bad key" not in str(error.value)
    assert "register server" not in str(error.value)


@pytest.mark.parametrize(
    "body",
    [
        (
            b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN">\n'
            b'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>error</title></head>'
            b'<body><div id="error500">bad key</div></body></html>'
        ),
        b"<html><head></head><body>error500</body></html>",
    ],
)
def test_http_200_html_error_page_is_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 브라우저용 오류 문서를 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as error:
        _client(FakeTransport(body)).links("001234")
    assert error.value.code == "access-denied"
    assert error.value.status == 200
    assert "bad key" not in str(error.value)
    # 오류 표시가 없는 짧은 HTML은 그대로 해석 오류다.
    with pytest.raises(ApiError) as plain:
        _client(FakeTransport(b"<html>")).links("001234")
    assert plain.value.code == "invalid-response"
