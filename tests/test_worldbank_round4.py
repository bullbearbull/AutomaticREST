"""세계은행 프리셋의 네 번째 버그 수정 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.worldbank import WorldBankClient

OK = 200


def _json(payload: object, status: int = OK) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례로 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> WorldBankClient:
    return WorldBankClient(transport=transport, limiter=RateLimiter(0.0))


def test_a_single_row_object_is_one_row() -> None:
    """행 목록이 행 하나짜리 객체로 와도 그 행을 돌려준다."""
    row = {
        "indicator": {"id": "AB.CD", "value": "가나다 지표"},
        "country": {"id": "KR", "value": "가나다 나라"},
        "countryiso3code": "KOR",
        "date": "2021",
        "value": None,
    }
    body = _json([{"page": 1, "pages": 1, "per_page": 1000, "total": 1}, row])
    rows = _client(FakeTransport([body])).data("AB.CD", "KOR")
    assert len(rows) == 1
    assert rows[0]["indicator_id"] == "AB.CD"
    assert rows[0]["value"] is None


@pytest.mark.parametrize(
    ("topics", "cell"),
    [({"id": "8", "value": "가나다 주제"}, "가나다 주제"), ({}, "")],
)
def test_a_single_topic_object_is_one_topic(topics: dict[str, str], cell: str) -> None:
    """주제 목록이 객체 하나로 와도 목록일 때와 같은 칸에 담는다."""
    row = {"id": "AB.CD", "name": "가나다 지표", "topics": topics}
    body = _json([{"page": 1, "pages": 1, "per_page": 1000, "total": 1}, [row]])
    rows = _client(FakeTransport([body])).indicators()
    assert rows[0]["topics"] == cell
    assert "topics_id" not in rows[0]
    assert "topics_name" not in rows[0]


def test_a_single_message_object_is_the_error() -> None:
    """오류 메시지가 객체 하나로 와도 그 코드와 글을 오류로 낸다."""
    body = _json([{"message": {"id": "120", "key": "Invalid value", "value": "가나다 오류"}}])
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([body])).data("AB.CD", "KOR")
    assert info.value.code == "120"
    assert info.value.message == "가나다 오류"
