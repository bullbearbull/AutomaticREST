"""법령 체계도와 위원회 결정문 프리셋에서 확인한 버그 재현 검사. 값은 모두 지어냈다."""

from __future__ import annotations

import json
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_committees import CommitteeClient
from automaticrest.collect.presets.law_tree import TreeClient

KEY = "round9-oc-1234567890"


class FakeTransport:
    """준비한 응답 하나를 돌려준다."""

    def __init__(self, payload: object) -> None:
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        return 200, self._body


def _basic(serial: int, name: str, kind: str) -> dict[str, Any]:
    return {"법령일련번호": str(serial), "법령명": name, "법종구분": kind}


def test_basic_info_as_one_item_list_keeps_children_in_place() -> None:
    """기본정보가 한 항목 목록으로 와도 아래 법령의 단계와 부모가 맞아야 한다."""
    payload = {
        "기본정보": [_basic(10, "가나다법", "법률")],
        "상하위법": {
            "시행령": {
                "기본정보": [_basic(20, "가나다법 시행령", "대통령령")],
                "상하위법": {"시행규칙": {"기본정보": _basic(30, "가나다법 시행규칙", "총리령")}},
            }
        },
    }
    client = TreeClient(KEY, transport=FakeTransport(payload), limiter=RateLimiter(0.0))

    rows = client.tree(10)

    assert [row["법령일련번호"] for row in rows] == ["10", "20", "30"]
    assert [row["단계"] for row in rows] == [1, 2, 3]
    assert [row["상위_법령일련번호"] for row in rows] == ["", "10", "20"]


@pytest.mark.parametrize(
    ("numbers", "texts"),
    [("", None), (None, ""), ([], ""), ("", []), ([""], [None]), ([" "], [])],
)
def test_empty_footnote_placeholders_are_not_a_mismatch(numbers: Any, texts: Any) -> None:
    """각주가 없을 때 빈 값 모양이 서로 달라도 오류가 아니라 빈 각주여야 한다."""
    payload = {
        "결정문일련번호": 40,
        "기관명": "가상 위원회",
        "각주번호": numbers,
        "각주내용": texts,
    }
    client = CommitteeClient(KEY, transport=FakeTransport(payload), limiter=RateLimiter(0.0))

    row = client.decision("nlrc", 40)

    assert row["각주"] == ""


def test_person_fields_nested_in_unknown_fields_are_removed() -> None:
    """알 수 없는 칸 안에 겹쳐 온 개인정보 필드도 행에 남으면 안 된다."""
    payload = {
        "결정문일련번호": 50,
        "기관명": "가상 위원회",
        "안건명": "가상 안건",
        "관련정보": {"신청인": "지어낸 이름", "메모": "남길 메모"},
        "담당목록": [{"피신청인": "지어낸 상대", "구분": "남길 구분"}],
    }
    client = CommitteeClient(KEY, transport=FakeTransport(payload), limiter=RateLimiter(0.0))

    row = client.decision("ppc", 50)

    assert row["관련정보"] == {"메모": "남길 메모"}
    assert row["담당목록"] == [{"구분": "남길 구분"}]
    assert "지어낸 이름" not in json.dumps(row, ensure_ascii=False)
    assert "지어낸 상대" not in json.dumps(row, ensure_ascii=False)
