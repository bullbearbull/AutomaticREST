"""금융상품·대만 주식 프리셋의 빈틈 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.finlife import FinlifeClient
from automaticrest.collect.presets.twse import TwseClient

#: 지어낸 키와 상품.
TEST_KEY = "made-up-finlife-key-9876543210"
SERVICE = "depositProductsSearch"
GROUP = "020000"
#: UTF-8 바이트 순서 표시.
BOM = b"\xef\xbb\xbf"


def _page(base: Any) -> tuple[int, bytes]:
    result = {
        "err_cd": "000",
        "err_msg": "정상",
        "now_page_no": 1,
        "max_page_no": "1",
        "baseList": base,
        "optionList": [],
    }
    return 200, json.dumps({"result": result}, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 제한 시간을 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.timeouts: list[Any] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url
        self.timeouts.append(timeout)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _finlife(transport: FakeTransport, **kwargs: Any) -> FinlifeClient:
    return FinlifeClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0), **kwargs)


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf, True, "30"])
def test_a_bad_timeout_is_rejected_before_sending(timeout: Any) -> None:
    """0 이하·끝이 없는 수·참·글자 제한 시간은 보내기 전에 거절한다."""
    finlife_transport = FakeTransport([_page([{"fin_prdt_cd": "AA0001"}])])
    with pytest.raises(ValueError, match="timeout"):
        _finlife(finlife_transport, timeout=timeout)
    assert finlife_transport.timeouts == []

    twse_transport = FakeTransport([(200, b"[]")])
    with pytest.raises(ValueError, match="timeout"):
        TwseClient(transport=twse_transport, limiter=RateLimiter(0.0), timeout=timeout)
    assert twse_transport.timeouts == []


def test_a_nonstandard_number_constant_is_invalid_response() -> None:
    """JSON에 없는 NaN·Infinity 상수가 행 값으로 들어오면 받지 않는다."""
    finlife_body = _page([{"fin_prdt_cd": "AA0001", "intr_rate": math.nan}])[1]
    with pytest.raises(ApiError) as caught:
        _finlife(FakeTransport([(200, finlife_body)])).search(SERVICE, GROUP)
    assert caught.value.code == "invalid-response"

    twse_body = '[{"公司代號": "1101", "資本額": Infinity}]'.encode()
    twse = TwseClient(transport=FakeTransport([(200, twse_body)]), limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as caught:
        twse.companies()
    assert caught.value.code == "invalid-response"


def test_a_utf8_bom_before_the_json_is_read() -> None:
    """본문 앞에 UTF-8 바이트 순서 표시가 붙어도 JSON을 읽는다."""
    status, body = _page([{"fin_prdt_cd": "AA0001", "fin_prdt_nm": "가상 예금"}])
    rows = _finlife(FakeTransport([(status, BOM + body)])).search(SERVICE, GROUP)
    assert rows.base == [{"fin_prdt_cd": "AA0001", "fin_prdt_nm": "가상 예금"}]

    twse_body = BOM + '[{"公司代號": "1101"}]'.encode()
    twse = TwseClient(transport=FakeTransport([(200, twse_body)]), limiter=RateLimiter(0.0))
    assert twse.companies() == [{"公司代號": "1101"}]


def test_finlife_rejects_double_bom() -> None:
    status, body = _page([{"fin_prdt_cd": "AA0001"}])
    client = _finlife(FakeTransport([(status, BOM + BOM + body)]))
    with pytest.raises(ApiError) as caught:
        client.search(SERVICE, GROUP)
    assert caught.value.code == "invalid-response"


def test_twse_rejects_double_bom() -> None:
    transport = FakeTransport([(200, BOM + BOM + b"[{}]")])
    client = TwseClient(transport=transport, limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as caught:
        client.companies()
    assert caught.value.code == "invalid-response"
