"""FinLife 쪽 넘김과 쪽 번호 확인의 빈틈을 시험한다."""

from __future__ import annotations

import json
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.finlife import (
    BASE_LIST,
    ERROR_CODE,
    ERROR_MESSAGE,
    INVALID_RESPONSE,
    NOW_PAGE_COUNT,
    OK_CODE,
    OPTION_LIST,
    PAGE_COUNT,
    RESULT,
    FinlifeClient,
)

KEY = "made-up-finlife-key-1234567890"
SERVICE = "depositProductsSearch"
GROUP = "020000"
PRODUCT_CODE = "AB0001"


def _page(
    base: list[Any],
    options: list[Any],
    max_page: int,
    now_page: int,
) -> tuple[int, bytes]:
    result = {
        ERROR_CODE: OK_CODE,
        ERROR_MESSAGE: "정상",
        PAGE_COUNT: max_page,
        NOW_PAGE_COUNT: now_page,
        BASE_LIST: base,
        OPTION_LIST: options,
    }
    return 200, json.dumps({RESULT: result}, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: list[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> FinlifeClient:
    return FinlifeClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _product() -> dict[str, Any]:
    return {"fin_co_no": "0010001", "fin_prdt_cd": PRODUCT_CODE, "fin_prdt_nm": "가상 예금"}


def _option() -> dict[str, Any]:
    return {"fin_co_no": "0010001", "fin_prdt_cd": PRODUCT_CODE, "save_trm": "12"}


def test_pagination_keeps_going_after_a_page_of_only_option_rows() -> None:
    responses = [
        _page([], [_option()], max_page=2, now_page=1),
        _page([_product()], [], max_page=2, now_page=2),
    ]
    transport = FakeTransport(responses)
    rows = _client(transport).search(SERVICE, GROUP)
    assert len(transport.urls) == 2
    assert rows.base == [_product()]
    assert rows.options == [_option()]


def test_a_page_number_mismatch_is_detected_on_a_page_of_only_option_rows() -> None:
    transport = FakeTransport([_page([], [_option()], max_page=3, now_page=9)])
    with pytest.raises(ApiError) as caught:
        _client(transport).search(SERVICE, GROUP)
    assert caught.value.code == INVALID_RESPONSE
