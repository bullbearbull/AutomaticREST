"""법령 체계도 프리셋에서 확인한 버그 재현 검사. 값은 모두 지어냈다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.law_tree import TreeClient

TEST_OC = "tree-oc-round5-1234"


class FakeTransport:
    """준비한 응답 하나를 돌려주고 받은 주소를 기록한다."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return 200, self._body


def _basic(serial: int, name: str, kind: str) -> dict[str, Any]:
    return {
        "법령ID": f"ID{serial}",
        "법령일련번호": str(serial),
        "공포일자": "20260301",
        "공포번호": "7",
        "법종구분": kind,
        "법령명": name,
        "시행일자": "20260901",
        "제개정구분": "제정",
        "본문상세링크": f"https://example.test/{serial}",
    }


def _rows(payload: object) -> list[dict[str, Any]]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    transport = FakeTransport(body)
    return TreeClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0)).tree(900)


def _kind_rows(rows: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(str(row["법령일련번호"]), str(row["구분"])) for row in rows]


def test_lower_laws_attached_to_a_branch_field_of_their_parent_are_followed() -> None:
    """응답처럼 시행령·시행규칙이 법령 객체 자신의 갈래 필드에 붙어 있어도 잇는다."""
    rule = {"기본정보": _basic(3, "가나다법 시행규칙", "총리령")}
    decree = {"기본정보": _basic(2, "가나다법 시행령", "대통령령"), "시행규칙": rule}
    direct = {"기본정보": _basic(4, "가나다법 직속 규칙", "총리령")}
    law = {"기본정보": _basic(1, "가나다법", "법률"), "시행령": decree, "시행규칙": direct}
    payload = {
        "법령체계도": {
            "기본정보": _basic(900, "가나다법", "법률"),
            "상하위법": {"법률": law},
        }
    }

    rows = _rows(payload)

    assert [row["법령일련번호"] for row in rows] == ["900", "1", "2", "3", "4"]
    assert [row["단계"] for row in rows] == [1, 2, 3, 4, 3]
    assert [row["상위_법령일련번호"] for row in rows] == ["", "900", "1", "2", "1"]
    assert _kind_rows(rows) == [
        ("900", "법률"),
        ("1", "법률"),
        ("2", "시행령"),
        ("3", "시행규칙"),
        ("4", "시행규칙"),
    ]
    for row in rows:
        assert "시행령" not in row
        assert "시행규칙" not in row


def test_value_objects_with_content_are_read_as_text() -> None:
    """기본정보 값이 content 객체로 와도 칸에는 그 글자가 담긴다."""
    basic = _basic(10, "가나다법", "대통령령")
    basic["법종구분"] = {"content": "대통령령", "법종구분코드": "A0003"}
    basic["제개정구분"] = {"content": "일부개정", "제개정구분코드": "B0002"}
    basic["소관부처"] = {"content": "가나다부", "소관부처코드": "1234567"}

    rows = _rows({"법령체계도": {"기본정보": basic}})

    row = rows[0]
    assert row["법종구분"] == "대통령령"
    assert row["구분"] == "대통령령"
    assert row["제개정구분"] == "일부개정"
    assert row["소관부처"] == "가나다부"


def test_related_laws_are_not_read_as_lower_laws() -> None:
    """`관련법령`의 법령은 아래 법령이 아니므로 행으로 잇지 않는다."""
    payload = {
        "법령체계도": {
            "기본정보": _basic(10, "가나다법", "법률"),
            "관련법령": {"법령": [{"기본정보": _basic(20, "라마바법", "법률")}]},
        }
    }

    rows = _rows(payload)

    assert [row["법령일련번호"] for row in rows] == ["10"]
    assert rows[0]["관련법령"]
