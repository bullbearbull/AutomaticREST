"""신구법 비교·법령용어의 중첩·비-200 오류 응답 회귀 테스트."""

from __future__ import annotations

import json

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets import law_compare, law_terms

OC = "round10-law-oc"


class FakeTransport:
    """준비한 응답 하나만 돌려준다."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self._status = status

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._status, self._body


def _json(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_law_compare_non_200_nested_json_and_xml_keep_error_message() -> None:
    """신구법 비교의 비-200 중첩 JSON·XML 오류 응답도 원문 메시지를 잃지 않는다."""
    nested = _json(
        {
            "Response": {
                "result": "사용자 인증에 실패하였습니다.",
                "msg": "가상 키를 확인해 주세요.",
            }
        }
    )
    client = law_compare.CompareClient(
        OC, transport=FakeTransport(nested, status=403), limiter=RateLimiter(0.0)
    )
    with pytest.raises(ApiError) as json_err:
        client.changes(1)
    assert json_err.value.code == "403"
    assert json_err.value.status == 403
    assert "사용자 인증에 실패하였습니다." in json_err.value.message
    assert "가상 키를 확인해 주세요." in json_err.value.message

    xml = (
        "<Response><result>요청이 거부되었습니다.</result>"
        "<msg>등록 정보를 확인하세요.</msg></Response>"
    ).encode()
    xml_client = law_compare.CompareClient(
        OC, transport=FakeTransport(xml, status=403), limiter=RateLimiter(0.0)
    )
    with pytest.raises(ApiError) as xml_err:
        xml_client.changes(1)
    assert xml_err.value.code == "403"
    assert xml_err.value.status == 403
    assert "요청이 거부되었습니다." in xml_err.value.message
    assert "등록 정보를 확인하세요." in xml_err.value.message


def test_law_terms_nested_json_error_envelope_on_http_200_is_access_denied() -> None:
    """법령용어 HTTP 200 중첩 `Response` 오류 JSON도 인증 거부로 읽는다."""
    body = _json(
        {
            "Response": {
                "result": "사용자 인증에 실패하였습니다.",
                "msg": "가상 서버 등록을 확인해 주세요.",
            }
        }
    )
    client = law_terms.TermClient(OC, transport=FakeTransport(body), limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as err:
        client.term("가상의말")
    assert err.value.code == "access-denied"
    assert err.value.status == 200
    assert "사용자 인증에 실패하였습니다." in err.value.message
    assert "가상 서버 등록을 확인해 주세요." in err.value.message


def test_law_terms_non_200_nested_json_and_xml_keep_error_message() -> None:
    """법령용어의 비-200 중첩 JSON·XML 오류 응답도 원문 메시지를 잃지 않는다."""
    nested = _json(
        {
            "Response": {
                "result": "사용자 인증에 실패하였습니다.",
                "msg": "가상 키를 확인해 주세요.",
            }
        }
    )
    client = law_terms.TermClient(
        OC, transport=FakeTransport(nested, status=403), limiter=RateLimiter(0.0)
    )
    with pytest.raises(ApiError) as json_err:
        client.term("가상의말")
    assert json_err.value.code == "403"
    assert json_err.value.status == 403
    assert "사용자 인증에 실패하였습니다." in json_err.value.message
    assert "가상 키를 확인해 주세요." in json_err.value.message

    xml = (
        "<Response><result>요청이 거부되었습니다.</result>"
        "<msg>등록 정보를 확인하세요.</msg></Response>"
    ).encode()
    xml_client = law_terms.TermClient(
        OC, transport=FakeTransport(xml, status=403), limiter=RateLimiter(0.0)
    )
    with pytest.raises(ApiError) as xml_err:
        xml_client.term("가상의말")
    assert xml_err.value.code == "403"
    assert xml_err.value.status == 403
    assert "요청이 거부되었습니다." in xml_err.value.message
    assert "등록 정보를 확인하세요." in xml_err.value.message
