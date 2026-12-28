"""국가법령정보 법령해석·재결례 후속 버그 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_rulings import RulingClient

TEST_OC = "fake-ruling-oc-1234567890"


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> RulingClient:
    return RulingClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def _record(**values: object) -> dict[str, Any]:
    record: dict[str, Any] = {
        "법령해석일련번호": 5,
        "안건명": "가상 안건",
        "회답": "가상 회답",
    }
    record.update(values)
    return record


def test_number_like_fields_and_empty_parts_do_not_lose_the_row() -> None:
    """코드·일자 필드가 숫자로 와도 행을 잃지 않고, 빈 조각은 빈 줄로 둔다."""
    record = _record(
        해석기관코드=12345,
        해석일자=20200102,
        질의요지=["첫째", None, "셋째"],
    )
    transport = FakeTransport([_json({"CgmExpcService": record})])
    row = _client(transport).ruling("moelCgmExpc", 5)
    assert row is not None
    assert row["해석기관코드"] == "12345"
    assert row["해석일자"] == "20200102"
    assert row["질의요지"] == "첫째\n\n셋째"


def test_html_leftovers_do_not_mix_into_the_text() -> None:
    """스크립트·스타일·주석은 빼고, 줄바꿈 표기는 하나로 맞춘다."""
    record = _record(
        회답=(
            "<style>.a{color:red}</style>첫 줄\r\n둘째&nbsp줄"
            "<!-- 메모 --><script>alert(1)</script><br>셋째 줄"
        )
    )
    transport = FakeTransport([_json({"CgmExpcService": record})])
    row = _client(transport).ruling("moelCgmExpc", 5)
    assert row is not None
    assert row["회답"] == "첫 줄\n둘째 줄\n셋째 줄"


@pytest.mark.parametrize(
    "body",
    [
        _json(
            {
                "Response": [
                    {
                        "result": "사용자 정보 검증에 실패하였습니다.",
                        "msg": "등록된 서버가 아닙니다.",
                    }
                ]
            }
        )[1],
        b'<?xml version="1.0" encoding="UTF-8"?><Response><msg>bad key</msg></Response>',
    ],
)
def test_error_envelope_in_a_list_or_with_one_part_is_access_denied(body: bytes) -> None:
    """목록으로 오거나 한쪽만 온 오류 응답도 인증 거부로 읽는다."""
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as info:
        _client(transport).ruling("moelCgmExpc", 5)
    assert info.value.code == "access-denied"


@pytest.mark.parametrize(
    "payload",
    [
        {"CgmExpcService": {"Law": "일치하는 법령해석이 없습니다."}},
        {"Law": ["일치하는 법령해석이 없습니다."]},
        {"moelCgmExpc": "  "},
    ],
)
def test_missing_item_shapes_return_none(payload: object) -> None:
    """겹쳐 오거나 목록으로 온 없음 안내는 빈 결과로 돌려준다."""
    transport = FakeTransport([_json(payload)])
    assert _client(transport).ruling("moelCgmExpc", 5) is None


def test_notice_beside_other_data_is_not_missing_at_any_depth() -> None:
    """겹쳐 온 안내 옆에 모르는 자료가 있으면 없는 항목으로 여기지 않는다."""
    payload = {"CgmExpcService": {"Law": "일치하는 법령해석이 없습니다.", "extra": [1, 2]}}
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).ruling("moelCgmExpc", 5)
    assert info.value.code == "invalid-response"
