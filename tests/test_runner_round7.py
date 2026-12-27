"""수집을 조각으로 나눠 돌리는 자리에서 찾은 버그의 회귀 테스트."""

from __future__ import annotations

import io
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

import pytest

from automaticrest import outbound
from automaticrest.catalog import CATALOG
from automaticrest.collect.client import RateLimiter
from automaticrest.connections import ConnectionStore
from automaticrest.datasets import WORLDBANK_DATA, worldbank_data
from automaticrest.load import DataStore, Loaded
from automaticrest.runner import Progress, ResumeError, RunResult, collect, resume


class _Response(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200


class _WorldBank:
    """요청한 지표의 행 하나를 돌려주는 세계은행 대역."""

    def __init__(self) -> None:
        self.requests: list[str] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        indicator = urllib.parse.urlsplit(request.full_url).path.rsplit("/", 1)[1]
        self.requests.append(indicator)
        row = {
            "indicator": {"id": indicator, "value": "보기"},
            "country": {"id": "KR", "value": "Korea, Rep."},
            "countryiso3code": "KOR",
            "date": "2024",
            "value": 1,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        }
        meta = {"page": 1, "pages": 1, "total": 1, "sourceid": "2"}
        return _Response(json.dumps([meta, [row]]).encode())


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _WorldBank:
    """실제로 보내는 자리를 대역으로 바꾸고 세계은행 연결을 켠다."""
    fake = _WorldBank()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    ConnectionStore().enable("worldbank")
    return fake


def test_resume_refuses_conditions_that_no_longer_split() -> None:
    """그때는 받았지만 지금은 나눌 수 없는 조건이면 `ResumeError`로 거절한다."""
    store = DataStore()
    dataset = CATALOG["apt_trade"].dataset
    conditions = {"lawd_cds": ["11110"], "deal_ymds": ["202413"]}
    store.start_run(dataset, "run_old", conditions, 1)
    with pytest.raises(ResumeError):
        resume("run_old")


def test_resume_does_not_call_a_run_finished_when_a_piece_is_missing() -> None:
    """끝난 조각 수가 맞아도 첫 조각이 없으면 끝난 수집이 아니다."""
    store = DataStore()
    conditions = {"indicators": ["A.A", "B.B"], "countries": ["KOR"]}
    store.start_run(WORLDBANK_DATA, "run_gap", conditions, 2)
    now = datetime.now(timezone.utc)
    for piece_no, indicator in ((2, "B.B"), (3, "A.A")):
        row: dict[str, Any] = {
            "source_id": "2",
            "indicator_id": indicator,
            "country_id": "KR",
            "date": "2024",
            "value": "1",
        }
        piece_conditions = {"indicator": indicator, "countries": ["KOR"]}
        store.load_piece(
            WORLDBANK_DATA, "run_gap", piece_no, piece_conditions, [row], collected_at=now
        )
    with pytest.raises(ResumeError):
        resume("run_gap")


def test_changing_the_plan_while_collecting_does_not_add_pieces(server: _WorldBank) -> None:
    """도는 동안 원래 계획의 조각 목록이 바뀌어도 처음 정한 조각만 받는다."""
    plan = worldbank_data(["A.A", "B.B"], ["KOR"])
    pieces = plan.pieces
    assert isinstance(pieces, list)

    def add_piece(progress: Progress) -> None:
        if progress.piece_no == 1:
            pieces.append(pieces[0])

    result = collect(plan, on_piece=add_piece)
    assert result.loaded == Loaded(received=2, added=2)
    assert server.requests == ["A.A", "B.B"]
    assert resume(result.run_id) == RunResult(result.run_id, Loaded())
    assert server.requests == ["A.A", "B.B"]


def test_a_null_unit_becomes_an_empty_unit() -> None:
    """단위 칸이 `null`로 와도 단위 칸이 없을 때와 같은 빈 글자로 둔다."""
    row = {
        "indicator": {"id": "A.A", "value": "보기"},
        "country": {"id": "KR", "value": "Korea, Rep."},
        "date": "2024",
        "value": 1,
        "unit": None,
    }
    body = json.dumps([{"pages": 1, "sourceid": "2"}, [row]]).encode()
    (piece,) = worldbank_data(["A.A"], ["KOR"]).pieces
    (received,) = piece.fetch(
        lambda _url, _timeout, _headers=None: (200, body), RateLimiter(0.0), ""
    )
    assert received["unit"] == ""
