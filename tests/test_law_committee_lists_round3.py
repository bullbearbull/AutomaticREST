"""위원회 결정문 오류 응답 회귀 테스트."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_committee_lists import CommitteeListClient

OC = "round3-committee-oc"


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def test_xml_access_denied_envelope_on_http_200_is_not_invalid_response() -> None:
    body = (
        "<Response>"
        "<result>사용자 정보 검증에 실패하였습니다.</result>"
        "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
        "</Response>"
    ).encode()
    client = CommitteeListClient(
        OC, transport=FakeTransport([(200, body)]), limiter=RateLimiter(0.0)
    )

    with pytest.raises(ApiError) as info:
        client.search("ppc")

    assert info.value.code == "access-denied"
    assert "사용자 정보 검증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message
