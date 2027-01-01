"""국가법령정보 법령해석·재결례 후속 버그 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_rulings import RulingClient

TEST_OC = "fake-ruling-oc-1234567890"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


class FakeTransport:
    """준비한 응답을 차례대로 돌려준다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def _client(transport: FakeTransport) -> RulingClient:
    return RulingClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def _record() -> dict[str, Any]:
    return {"법령해석일련번호": 5, "안건명": "가상 안건", "회답": "가상 회답"}


@pytest.mark.parametrize(
    "body",
    [
        _json({"Law": "일치하는 법령해석이 없습니다."}, status=404)[1],
        ('<?xml version="1.0" encoding="UTF-8"?><Law>일치하는 법령해석이 없습니다.</Law>').encode(),
    ],
)
def test_missing_item_notice_with_404_returns_none(body: bytes) -> None:
    """404와 함께 온 없음 안내는 오류가 아니라 빈 결과로 돌려준다."""
    transport = FakeTransport([(404, body)])
    assert _client(transport).ruling("moelCgmExpc", 5) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"Response": {"result": "사용자 정보 검증에 실패하였습니다."}},
        {"Response": {"msg": "등록된 서버가 아닙니다."}},
    ],
)
def test_json_error_envelope_with_one_part_is_access_denied(payload: object) -> None:
    """JSON 오류 응답에 result나 msg 하나만 와도 인증 거부로 읽는다."""
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).ruling("moelCgmExpc", 5)
    assert info.value.code == "access-denied"


def test_notice_beside_an_empty_record_shell_returns_none() -> None:
    """없음 안내 옆의 빈 항목 껍데기는 빈 행이 아니라 빈 결과로 돌려준다."""
    payload = {
        "Law": "일치하는 법령해석이 없습니다.",
        "CgmExpcService": {"법령해석일련번호": None, "안건명": "", "회답": "  "},
    }
    assert _client(FakeTransport([_json(payload)])).ruling("moelCgmExpc", 5) is None


def test_notice_beside_a_filled_record_still_returns_the_row() -> None:
    """없음 안내 옆에 실제 항목이 있으면 행을 그대로 돌려준다."""
    payload = {"Law": "일치하는 법령해석이 없습니다.", "CgmExpcService": _record()}
    row = _client(FakeTransport([_json(payload)])).ruling("moelCgmExpc", 5)
    assert row is not None
    assert row["안건명"] == "가상 안건"
