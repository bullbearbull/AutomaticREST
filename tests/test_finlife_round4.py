"""FinLife 프리셋의 권역 인자 확인 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.finlife import (
    BASE_LIST,
    ERROR_CODE,
    ERROR_MESSAGE,
    OK_CODE,
    OPTION_LIST,
    PAGE_COUNT,
    RESULT,
    collect_finlife,
)

#: 지어낸 키.
TEST_KEY = "qz7+test/key 42=ok"
COMPANY_SERVICE = "depositProductsSearch"
BANK_GROUP = "020000"
BANK = "테스트은행"
PRODUCT = "테스트 정기예금"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _page() -> tuple[int, bytes]:
    result = {
        ERROR_CODE: OK_CODE,
        ERROR_MESSAGE: "정상",
        PAGE_COUNT: "1",
        BASE_LIST: [
            {
                "dcls_month": "201501",
                "fin_co_no": "0099999",
                "fin_prdt_cd": "TZ0001",
                "kor_co_nm": BANK,
                "fin_prdt_nm": PRODUCT,
            }
        ],
        OPTION_LIST: [],
    }
    return _json({RESULT: result})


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


@pytest.mark.parametrize("bad_groups", [123, 1.5, {BANK_GROUP: "은행"}])
def test_groups_that_are_neither_a_string_nor_a_list_are_rejected(
    tmp_path: Path, bad_groups: Any
) -> None:
    transport = FakeTransport([_page()])
    with pytest.raises(ValueError):
        collect_finlife(
            tmp_path,
            COMPANY_SERVICE,
            bad_groups,
            auth_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
