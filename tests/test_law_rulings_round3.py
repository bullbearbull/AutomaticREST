"""국가법령정보 법령해석·재결례 후속 버그 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_rulings import RulingClient, collect_rulings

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


def _record(item_id: int, **values: object) -> dict[str, Any]:
    record: dict[str, Any] = {
        "법령해석일련번호": item_id,
        "안건명": f"가상 안건 {item_id}",
        "회답": f"가상 회답 {item_id}",
    }
    record.update(values)
    return record


@pytest.mark.parametrize(
    "body",
    [
        json.dumps(
            {
                "Response": {
                    "result": "사용자 정보 검증에 실패하였습니다.",
                    "msg": "등록된 서버가 아닙니다.",
                }
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        (
            '<?xml version="1.0" encoding="UTF-8"?><Response>'
            "<result>사용자 정보 검증에 실패하였습니다.</result>"
            "<msg>등록된 서버가 아닙니다.</msg></Response>"
        ).encode(),
        (
            "<!DOCTYPE html><html><head><title>국가법령정보 공동활용</title></head>"
            '<body><div id="error500">페이지 접속에 실패하였습니다.</div></body></html>'
        ).encode(),
    ],
)
def test_http_200_error_answers_are_access_denied(body: bytes) -> None:
    """HTTP 200으로 온 오류 응답은 인증 거부로 읽는다."""
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as info:
        _client(transport).ruling("moelCgmExpc", 81822)
    assert info.value.code == "access-denied"
    assert info.value.status == 200


def test_missing_number_between_found_numbers_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """없는 번호 안내가 사이에 있어도 있는 번호를 모두 저장한다."""
    notice = {"Law": "일치하는 법령해석이 없습니다.  번호를 확인하여 주십시오."}
    transport = FakeTransport(
        [
            _json({"CgmExpcService": _record(1)}),
            _json(notice),
            _json({"CgmExpcService": _record(3)}),
        ]
    )
    path = collect_rulings(
        tmp_path,
        "moelCgmExpc",
        [1, 2, 3],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["법령해석일련번호"] for row in rows] == ["1", "3"]
    assert "2" in capsys.readouterr().err


@pytest.mark.parametrize(
    "body",
    [
        json.dumps(
            {"Law": "일치하는 법령해석이 없습니다.  번호를 확인하여 주십시오."},
            ensure_ascii=False,
        ).encode("utf-8"),
        ('<?xml version="1.0" encoding="UTF-8"?><Law>일치하는 법령해석이 없습니다.</Law>').encode(),
    ],
)
def test_missing_number_notice_returns_none(body: bytes) -> None:
    """없는 번호 안내는 오류가 아니라 빈 결과로 돌려준다."""
    transport = FakeTransport([(200, body)])
    assert _client(transport).ruling("moelCgmExpc", 2) is None


@pytest.mark.parametrize(
    ("target", "name"),
    [
        ("moelCgmExpc", "고용노동부 법령해석"),
        ("molitCgmExpc", "국토교통부 법령해석"),
        ("ttSpecialDecc", "조세심판원 특별행정심판재결례"),
        ("kmstSpecialDecc", "해양안전심판원 특별행정심판재결례"),
    ],
)
def test_missing_number_notice_with_the_agency_name_returns_none(target: str, name: str) -> None:
    """안내에 기관과 자료의 이름이 길게 와도 없는 번호로 읽는다."""
    notice = {"Law": f"일치하는 {name}이 없습니다.  이름을 확인하여 주십시오."}
    transport = FakeTransport([_json(notice)])
    assert _client(transport).ruling(target, 999999999) is None


def test_long_texts_drop_html_tags_and_turn_breaks_into_lines() -> None:
    """긴 글 안의 HTML 태그와 줄바꿈 표기를 글로 다듬는다."""
    record = _record(
        81823,
        질의요지="첫 줄<br/>둘째 줄&nbsp;끝",
        회답='<b>답변</b> <img id="1"></img>본문',
        이유="근거 <개정 2020.1.1.> 보존",
    )
    transport = FakeTransport([_json({"CgmExpcService": record})])
    row = _client(transport).ruling("moelCgmExpc", 81823)
    assert row is not None
    assert row["질의요지"] == "첫 줄\n둘째 줄 끝"
    assert row["회답"] == '답변 <img id="1"></img>본문'
    assert row["이유"] == "근거 <개정 2020.1.1.> 보존"


def test_table_cells_stay_apart_and_spaced_inequality_stays() -> None:
    """표의 칸은 붙이지 않고, 띄어 쓴 부등호는 태그로 보지 않는다."""
    record = _record(
        81824,
        질의요지="<table><tr><td>100</td><td>200</td></tr></table>",
        회답="x < a 이고 y > 0",
        이유="가<br/>나",
    )
    transport = FakeTransport([_json({"CgmExpcService": record})])
    row = _client(transport).ruling("moelCgmExpc", 81824)
    assert row is not None
    assert row["질의요지"] == "100 200"
    assert row["회답"] == "x < a 이고 y > 0"
