"""KOSIS 프리셋의 오류 응답과 입력 확인 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets import kosis
from automaticrest.collect.presets.kosis import KosisClient

#: 지어낸 키.
TEST_KEY = "round4-kosis-fake-key-123"
VIEW_CD = "ZZ_FAKE_TITLE"
ORG_ID = "991"
TBL_ID = "TZ_FAKE_01"


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _xml(code: str, message: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" ?>'
        f"<error><err>{code}</err><errMsg>{message}</errMsg></error>"
    ).encode()


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> KosisClient:
    return KosisClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _data(client: KosisClient, **overrides: Any) -> list[dict[str, Any]]:
    options: dict[str, Any] = {
        "org_id": ORG_ID,
        "tbl_id": TBL_ID,
        "itm_id": "A10",
        "obj_l1": "00",
        "prd_se": "Y",
        "start": "2020",
        "end": "2023",
    }
    options.update(overrides)
    return client.statistics_data(**options)


def test_xml_error_envelope_on_http_200_uses_the_server_code_and_message() -> None:
    transport = FakeTransport([(200, _xml("11", "가상 인증키를 확인하세요."))])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))

    assert info.value.code == "11"
    assert info.value.message == "가상 인증키를 확인하세요."
    assert info.value.status == 200


def test_xml_no_data_envelope_on_http_200_returns_an_empty_list() -> None:
    transport = FakeTransport([(200, _xml("30", "가상 조회 결과가 없습니다."))])
    assert _data(_client(transport)) == []
    assert len(transport.urls) == 1


@pytest.mark.parametrize("code", ["40", "41"])
def test_xml_limit_envelope_on_http_200_raises_limit_exceeded(code: str) -> None:
    transport = FakeTransport([(200, _xml(code, "가상 호출 한도입니다."))])
    with pytest.raises(ApiLimitExceeded) as info:
        _data(_client(transport))

    assert info.value.code == code
    assert info.value.message == "가상 호출 한도입니다."
    assert info.value.status == 200


def test_xml_too_many_rows_on_http_200_adds_guidance() -> None:
    transport = FakeTransport([(200, _xml("31", "가상 결과가 너무 많습니다."))])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))

    assert info.value.code == "31"
    assert info.value.message.startswith("가상 결과가 너무 많습니다.")
    assert kosis.TOO_MANY_ROWS_GUIDANCE in info.value.message


def test_xml_error_on_http_error_prefers_the_server_code() -> None:
    transport = FakeTransport([(500, _xml("21", "가상 요청 값이 잘못되었습니다."))])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))

    assert info.value.code == "21"
    assert info.value.message == "가상 요청 값이 잘못되었습니다."
    assert info.value.status == 500


def test_xml_error_message_masks_the_key() -> None:
    transport = FakeTransport([(200, _xml("11", f"다시 보내지 마세요: {TEST_KEY}"))])
    with pytest.raises(ApiError) as info:
        _data(_client(transport))

    assert TEST_KEY not in info.value.message
    assert kosis.MASK in info.value.message


INVALID_TYPE_CASES: list[tuple[str, Any]] = [
    ("org_id", 991),
    ("org_id", None),
    ("org_id", b"991"),
    ("tbl_id", 123),
    ("itm_id", 123),
    ("itm_id", ["A10", 20]),
    ("itm_id", {"A10": 1}),
    ("obj_l1", {"00": 1}),
    ("obj_ls", 123),
    ("obj_ls", b"A01"),
    ("obj_ls", ["A", None]),
    ("prd_se", None),
    ("start", 2020),
    ("end", b"2023"),
]


@pytest.mark.parametrize(("name", "value"), INVALID_TYPE_CASES)
def test_statistics_data_rejects_non_string_types_before_a_request(name: str, value: Any) -> None:
    transport = FakeTransport([_json([])])
    with pytest.raises(ValueError):
        _data(_client(transport), **{name: value})

    assert transport.urls == []


@pytest.mark.parametrize("parent", [None, 123, b"A"])
def test_statistics_list_rejects_a_non_string_parent(parent: Any) -> None:
    transport = FakeTransport([_json([])])
    with pytest.raises(ValueError):
        _client(transport).statistics_list(VIEW_CD, parent)

    assert transport.urls == []


@pytest.mark.parametrize("keyword", [123, None, b"query"])
def test_search_rejects_a_non_string_keyword(keyword: Any) -> None:
    transport = FakeTransport([_json([])])
    with pytest.raises(ValueError):
        _client(transport).search(keyword)

    assert transport.urls == []
