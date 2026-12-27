"""FinLife 프리셋의 빈틈 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.finlife import (
    BASE_LIST,
    ERROR_CODE,
    ERROR_MESSAGE,
    NOW_PAGE_COUNT,
    OK_CODE,
    OPTION_LIST,
    PAGE_COUNT,
    RESULT,
    FinlifeClient,
)

#: 지어낸 키와 상품.
TEST_KEY = "made-up-finlife-key-9876543210"
SERVICE = "depositProductsSearch"
GROUP = "020000"


def _product(code: str) -> dict[str, Any]:
    return {"fin_co_no": "0010001", "fin_prdt_cd": code, "fin_prdt_nm": "가상 예금"}


def _page(
    base: list[Any],
    *,
    err_cd: Any = OK_CODE,
    max_page: Any = "1",
    now_page: Any = 1,
) -> tuple[int, bytes]:
    result: dict[str, Any] = {
        ERROR_CODE: err_cd,
        ERROR_MESSAGE: "정상",
        NOW_PAGE_COUNT: now_page,
        BASE_LIST: base,
        OPTION_LIST: [],
    }
    if max_page is not None:
        result[PAGE_COUNT] = max_page
    return 200, json.dumps({RESULT: result}, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> FinlifeClient:
    return FinlifeClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def test_whitespace_padded_error_code_and_page_count_are_read() -> None:
    """공백이 붙은 성공 코드와 전체 쪽 수를 읽어 두 쪽을 모두 모은다."""
    transport = FakeTransport(
        [
            _page([_product("AA0001")], err_cd=" 000 ", max_page=" 2 ", now_page=" 1 "),
            _page([_product("AA0002")], err_cd=" 000 ", max_page=" 2 ", now_page=" 2 "),
        ]
    )
    rows = _client(transport).search(SERVICE, GROUP)
    assert [row["fin_prdt_cd"] for row in rows.base] == ["AA0001", "AA0002"]
    assert len(transport.urls) == 2


def test_a_later_page_without_a_page_count_keeps_the_known_last_page() -> None:
    """뒤쪽 페이지가 전체 쪽 수를 빼먹어도 처음 알린 마지막 쪽까지 모은다."""
    transport = FakeTransport(
        [
            _page([_product("BB0001")], max_page=3, now_page=1),
            _page([_product("BB0002")], max_page=None, now_page=2),
            _page([_product("BB0003")], max_page=None, now_page=3),
        ]
    )
    rows = _client(transport).search(SERVICE, GROUP)
    assert [row["fin_prdt_cd"] for row in rows.base] == ["BB0001", "BB0002", "BB0003"]
    assert len(transport.urls) == 3


def test_a_later_page_with_a_smaller_page_count_keeps_the_known_last_page() -> None:
    """뒤쪽 페이지가 전체 쪽 수를 줄여 알려도 처음 알린 마지막 쪽까지 모은다."""
    transport = FakeTransport(
        [
            _page([_product("CC0001")], max_page=3, now_page=1),
            _page([_product("CC0002")], max_page=2, now_page=2),
            _page([_product("CC0003")], max_page=2, now_page=3),
        ]
    )
    rows = _client(transport).search(SERVICE, GROUP)
    assert [row["fin_prdt_cd"] for row in rows.base] == ["CC0001", "CC0002", "CC0003"]
    assert len(transport.urls) == 3


def test_an_unknown_service_error_does_not_repeat_the_given_value() -> None:
    """서비스 이름 오류는 받은 값을 그대로 되돌려주지 않는다."""
    transport = FakeTransport([])
    with pytest.raises(ValueError) as caught:
        _client(transport).search(TEST_KEY, GROUP)
    assert TEST_KEY not in str(caught.value)
    assert transport.urls == []


def test_an_unknown_group_error_does_not_repeat_the_given_value() -> None:
    """권역 코드 오류는 받은 값을 그대로 되돌려주지 않는다."""
    transport = FakeTransport([])
    with pytest.raises(ValueError) as caught:
        _client(transport).search(SERVICE, TEST_KEY)
    assert TEST_KEY not in str(caught.value)
    assert transport.urls == []
