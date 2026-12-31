"""법령 변경·삭제와 위원회 목록의 비-200 중첩 JSON·XML 오류 메시지 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_changes_daily import LawChangeClient
from automaticrest.collect.presets.law_committee_lists import CommitteeListClient

OC = "round10-changes-oc"


class FakeTransport:
    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        _ = (url, timeout)
        return self._responses.pop(0)


def _nested_json_error() -> bytes:
    return json.dumps(
        {
            "Response": {
                "result": "사용자 인증에 실패하였습니다.",
                "msg": "OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.",
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")


def _xml_error() -> bytes:
    return (
        "<Response>"
        "<result>사용자 인증에 실패하였습니다.</result>"
        "<msg>OPEN API 호출 시 서버장비의 IP주소를 등록해 주세요.</msg>"
        "</Response>"
    ).encode()


@pytest.mark.parametrize("body", [_nested_json_error(), _xml_error()])
def test_law_changes_daily_non_200_nested_json_and_xml_keep_error_message(body: bytes) -> None:
    client = LawChangeClient(OC, transport=FakeTransport([(403, body)]), limiter=RateLimiter(0.0))

    with pytest.raises(ApiError) as info:
        client.changed("20260101", "20260101")

    assert info.value.code == "403"
    assert info.value.status == 403
    assert "사용자 인증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message


@pytest.mark.parametrize("body", [_nested_json_error(), _xml_error()])
def test_law_committee_lists_non_200_nested_json_and_xml_keep_error_message(body: bytes) -> None:
    client = CommitteeListClient(
        OC, transport=FakeTransport([(403, body)]), limiter=RateLimiter(0.0)
    )

    with pytest.raises(ApiError) as info:
        client.search("ppc")

    assert info.value.code == "403"
    assert info.value.status == 403
    assert "사용자 인증에 실패하였습니다." in info.value.message
    assert "IP주소" in info.value.message
