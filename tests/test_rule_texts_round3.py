"""행정규칙·자치법규 오류 응답 회귀 테스트."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.admrul_text import AdmrulTextClient
from automaticrest.collect.presets.ordin_text import OrdinTextClient

OC = "round3-rule-text-oc"
XML_ERROR = (
    "<Response>"
    "<result>사용자 정보 검증에 실패하였습니다.</result>"
    "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
    "</Response>"
).encode()


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _assert_access_denied(action: Callable[[], object]) -> None:
    with pytest.raises(ApiError) as info:
        action()
    assert info.value.code == "access-denied"
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


def test_admrul_xml_access_denied_envelope_on_http_200() -> None:
    client = AdmrulTextClient(
        OC, transport=FakeTransport([(200, XML_ERROR)]), limiter=RateLimiter(0.0)
    )
    _assert_access_denied(lambda: client.text(1))


def test_ordin_xml_access_denied_envelope_on_http_200() -> None:
    client = OrdinTextClient(
        OC, transport=FakeTransport([(200, XML_ERROR)]), limiter=RateLimiter(0.0)
    )
    _assert_access_denied(lambda: client.text(mst=1))
