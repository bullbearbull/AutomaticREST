"""세계은행 프리셋의 아홉 번째 버그 수정 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.worldbank import INVALID_RESPONSE, WorldBankClient

OK = 200


class FakeTransport:
    """준비한 응답을 차례로 돌려주고 받은 주소를 모은다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> WorldBankClient:
    return WorldBankClient(transport=transport, limiter=RateLimiter(0.0))


def _body(meta: dict[str, object], rows: object) -> tuple[int, bytes]:
    return OK, json.dumps([meta, rows], ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "30"])
def test_an_invalid_timeout_is_rejected_when_making_the_client(timeout: object) -> None:
    """0 이하·무한·숫자가 아닌 타임아웃은 만들 때 거절한다."""
    with pytest.raises(ValueError):
        WorldBankClient(
            transport=FakeTransport([]),
            limiter=RateLimiter(0.0),
            timeout=timeout,  # type: ignore[arg-type]
        )


def test_a_page_count_with_outer_whitespace_is_read() -> None:
    """쪽 수 앞뒤에 공백이 있어도 쪽 번호처럼 읽어 다음 쪽까지 받는다."""
    first = _body({"page": " 1 ", "pages": " 2 "}, [{"id": "A"}])
    second = _body({"page": 2, "pages": 2}, [{"id": "B"}])
    transport = FakeTransport([first, second])
    rows = _client(transport).countries()
    assert rows == [{"id": "A"}, {"id": "B"}]
    assert len(transport.urls) == 2


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_non_json_number_constant_is_invalid_response(constant: str) -> None:
    """JSON에 없는 숫자 상수는 값으로 받아들이지 않는다."""
    body = f'[{{"page": 1, "pages": 1}}, [{{"id": "A", "value": {constant}}}]]'.encode()
    transport = FakeTransport([(OK, body)])
    with pytest.raises(ApiError) as caught:
        _client(transport).countries()
    assert caught.value.code == INVALID_RESPONSE
