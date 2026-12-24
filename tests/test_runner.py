"""수집에서 저장까지의 테스트 — 세계은행 응답의 대역을 출구에 끼워 끝까지 돌린다."""

from __future__ import annotations

import csv
import io
import json
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from automaticrest import outbound
from automaticrest.audit import AuditLog
from automaticrest.collect.client import ApiConnectionError, ApiError, RateLimiter
from automaticrest.connections import ConnectionStore
from automaticrest.datasets import WORLDBANK_DATA, Plan, worldbank_data
from automaticrest.limits import LimitStore, RequestLimitReached
from automaticrest.load import DataStore, Loaded, RunInUseError
from automaticrest.outbound import ConnectionDisabledError
from automaticrest.runner import ResumeError, RunResult, collect, resume

POPULATION = "SP.POP.TOTL"
GDP = "NY.GDP.MKTP.CD"
WOMEN = "SP.POP.TOTL.FE.IN"

#: 지표마다 (이름, 나라의 ISO2 코드, ISO3 코드, 이름, 연도, 값). 소득 묶음에는 ISO3 코드가 없다.
VALUES: dict[str, list[tuple[str, str, str, str, str, object]]] = {
    POPULATION: [
        ("Population, total", "KR", "KOR", "Korea, Rep.", "2021", 51769539),
        ("Population, total", "KR", "KOR", "Korea, Rep.", "2020", 51836239),
        ("Population, total", "XD", "", "High income", "2021", 1000),
        ("Population, total", "XM", "", "Low income", "2021", None),
    ],
    GDP: [("GDP (current US$)", "KR", "KOR", "Korea, Rep.", "2021", 1943893173112.12)],
    WOMEN: [("Population, female", "KR", "KOR", "Korea, Rep.", "2021", 25893826)],
}


class _Response(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200


class _WorldBank:
    """세계은행 대역 — 요청한 지표의 값을 실제 응답과 같은 모양으로 `per_page`개씩 돌려준다."""

    def __init__(self) -> None:
        self.values = {name: list(rows) for name, rows in VALUES.items()}
        self.source: object = "2"
        self.per_page = 1000
        self.failing: set[str] = set()
        self.requests: list[tuple[str, str]] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        parts = urllib.parse.urlsplit(request.full_url)
        indicator = parts.path.rsplit("/", 1)[1]
        page = int(urllib.parse.parse_qs(parts.query)["page"][0])
        self.requests.append((indicator, str(page)))
        if indicator in self.failing:
            raise urllib.error.URLError("연결하지 않음")
        rows = [self._row(indicator, *values) for values in self.values[indicator]]
        shown = rows[(page - 1) * self.per_page : page * self.per_page]
        pages = -(-len(rows) // self.per_page)
        meta: dict[str, object] = {"page": page, "pages": pages, "total": len(rows)}
        if self.source is not None:
            meta["sourceid"] = self.source
        return _Response(json.dumps([meta, shown]).encode())

    @staticmethod
    def _row(
        code: str, name: str, iso2: str, iso3: str, country: str, date: str, value: object
    ) -> dict[str, Any]:
        return {
            "indicator": {"id": code, "value": name},
            "country": {"id": iso2, "value": country},
            "countryiso3code": iso3,
            "date": date,
            "value": value,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        }


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _WorldBank:
    """실제로 보내는 자리를 대역으로 바꾸고, 소켓을 쓰면 실패하게 한다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    fake = _WorldBank()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    return fake


@pytest.fixture
def enabled() -> None:
    ConnectionStore().enable("worldbank")


def _collect(plan: Plan) -> RunResult:
    return collect(plan, limiter=RateLimiter(0.0))


def _query(sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(DataStore().path)) as db:
        return db.execute(sql).fetchall()


def _requests() -> list[dict[str, Any]]:
    """감사 로그에 남은 요청 기록."""
    records = [json.loads(record.body) for record in AuditLog().read(1000)]
    return [record for record in records if record["action"] == "request"]


@pytest.mark.usefixtures("enabled")
def test_collecting_twice_stores_every_row_once(server: _WorldBank, tmp_path: Path) -> None:
    server.per_page = 3
    plan = worldbank_data([POPULATION, GDP], ["KOR", "XD", "XM"], date="2020:2021")
    first = _collect(plan)
    assert first.loaded == Loaded(received=5, added=5)
    assert server.requests == [(POPULATION, "1"), (POPULATION, "2"), (GDP, "1")]
    path = DataStore().export_csv(WORLDBANK_DATA, tmp_path / "first.csv")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert list(rows[0]) == [
        "source_id",
        "indicator_id",
        "country_id",
        "date",
        "indicator_name",
        "country_name",
        "countryiso3code",
        "value",
        "unit",
        "obs_status",
        "decimal",
    ]
    shown = [(row["indicator_id"], row["country_id"], row["date"], row["value"]) for row in rows]
    assert shown == [
        (GDP, "KR", "2021", "1943893173112.12"),
        (POPULATION, "KR", "2020", "51836239"),
        (POPULATION, "KR", "2021", "51769539"),
        (POPULATION, "XD", "2021", "1000"),
        (POPULATION, "XM", "2021", ""),
    ]
    assert {row["source_id"] for row in rows} == {"2"}
    second = _collect(plan)
    assert second.loaded == Loaded(received=5, unchanged=5)
    assert second.run_id != first.run_id
    again = DataStore().export_csv(WORLDBANK_DATA, tmp_path / "second.csv")
    assert again.read_bytes() == path.read_bytes()


@pytest.mark.usefixtures("enabled", "server")
def test_overlapping_conditions_do_not_store_a_row_twice() -> None:
    _collect(worldbank_data(POPULATION, date="2020:2021"))
    result = _collect(worldbank_data([POPULATION, GDP], "KOR", mrv=2, source=2))
    assert result.loaded == Loaded(received=5, added=1, unchanged=4)


@pytest.mark.usefixtures("enabled")
def test_another_source_is_stored_next_to_the_first(server: _WorldBank) -> None:
    _collect(worldbank_data(GDP))
    server.source = "40"
    assert _collect(worldbank_data(GDP, source=40)).loaded == Loaded(received=1, added=1)
    assert _query("SELECT source_id FROM worldbank_data ORDER BY 1") == [("2",), ("40",)]


@pytest.mark.usefixtures("enabled")
def test_a_revised_value_replaces_the_old_one(server: _WorldBank) -> None:
    _collect(worldbank_data(GDP))
    server.values[GDP] = [(*server.values[GDP][0][:-1], 1.5)]
    assert _collect(worldbank_data(GDP)).loaded == Loaded(received=1, changed=1)
    assert _query("SELECT value FROM worldbank_data") == [("1.5",)]
    ((old,),) = _query("SELECT row FROM replaced_rows")
    assert json.loads(old)["value"] == "1943893173112.12"


@pytest.mark.usefixtures("enabled")
def test_a_failed_piece_keeps_the_finished_ones(server: _WorldBank) -> None:
    server.failing = {GDP}
    plan = worldbank_data([POPULATION, GDP])
    with pytest.raises(ApiConnectionError):
        _collect(plan)
    assert _query("SELECT COUNT(*) FROM worldbank_data") == [(4,)]
    assert _query("SELECT piece_count, (SELECT COUNT(*) FROM pieces) FROM runs") == [(2, 1)]
    server.failing = set()
    assert _collect(plan).loaded == Loaded(received=5, added=1, unchanged=4)


@pytest.mark.usefixtures("enabled")
def test_a_stopped_run_continues_from_the_first_unfinished_piece(
    server: _WorldBank, tmp_path: Path
) -> None:
    server.per_page = 1
    server.failing = {GDP}
    plan = worldbank_data([POPULATION, GDP, WOMEN], ["KOR", "XD", "XM"])
    started: list[str] = []
    with pytest.raises(ApiConnectionError):
        collect(plan, on_start=started.append)
    (run_id,) = started
    server.failing = set()
    server.requests.clear()
    pieces: list[tuple[str, int, int]] = []
    result = resume(
        run_id, on_piece=lambda done: pieces.append((done.run_id, done.piece_no, done.piece_count))
    )
    assert result == RunResult(run_id, Loaded(received=2, added=2))
    assert server.requests == [(GDP, "1"), (WOMEN, "1")]
    assert pieces == [(run_id, 2, 3), (run_id, 3, 3)]
    (record,) = DataStore().runs(10)
    assert (record.pieces_done, record.piece_count) == (3, 3)
    assert record.loaded == Loaded(received=6, added=6)
    resumed = DataStore().export_csv(WORLDBANK_DATA, tmp_path / "resumed.csv").read_bytes()
    # 끊기지 않고 받은 것과 결과가 같다.
    assert _collect(plan).loaded == Loaded(received=6, unchanged=6)
    assert DataStore().export_csv(WORLDBANK_DATA, tmp_path / "again.csv").read_bytes() == resumed


@pytest.mark.usefixtures("enabled")
def test_a_piece_stopped_halfway_starts_from_its_first_page(server: _WorldBank) -> None:
    server.per_page = 2
    LimitStore().save("worldbank", {"day": 3})
    started: list[str] = []
    plan = worldbank_data([GDP, POPULATION])
    # 하루에 두 건까지라, 두 번째 조각의 첫 쪽까지만 받고 멈춘다.
    with pytest.raises(RequestLimitReached) as info:
        collect(plan, on_start=started.append)
    assert info.value.retry_at is not None
    assert server.requests == [(GDP, "1"), (POPULATION, "1")]
    assert _query("SELECT COUNT(*) FROM worldbank_data") == [(1,)]
    LimitStore().reset("worldbank")
    server.requests.clear()
    assert resume(started[0]).loaded == Loaded(received=4, added=4)
    assert server.requests == [(POPULATION, "1"), (POPULATION, "2")]


@pytest.mark.usefixtures("enabled")
def test_a_finished_run_is_not_collected_again(server: _WorldBank) -> None:
    run_id = _collect(worldbank_data(GDP)).run_id
    server.requests.clear()
    assert resume(run_id) == RunResult(run_id, Loaded())
    assert server.requests == []
    with pytest.raises(ValueError, match="그런 번호의 수집이 없습니다"):
        resume("run_0")


@pytest.mark.usefixtures("enabled")
@pytest.mark.parametrize(
    "change",
    [
        "UPDATE runs SET piece_count = 3",
        "UPDATE pieces SET conditions = '{}'",
        "UPDATE runs SET dataset = 'unknown'",
    ],
)
def test_a_run_that_cannot_be_split_the_same_way_is_refused(
    change: str, server: _WorldBank
) -> None:
    server.failing = {GDP}
    with pytest.raises(ApiConnectionError):
        _collect(worldbank_data([POPULATION, GDP]))
    with closing(sqlite3.connect(DataStore().path)) as db, db:
        db.execute(change)
    server.failing = set()
    server.requests.clear()
    ((run_id,),) = _query("SELECT run_id FROM runs")
    with pytest.raises(ResumeError):
        resume(run_id)
    assert server.requests == []


@pytest.mark.usefixtures("enabled")
def test_the_collected_time_is_when_the_piece_started(
    server: _WorldBank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """먼저 받기 시작한 수집이 나중에 끝나도, 그 사이에 받은 새 값을 덮지 않는다."""
    respond = server.open
    server.values[GDP] = [(*server.values[GDP][0][:-1], "old")]

    def overtaken(request: urllib.request.Request, timeout: float) -> _Response:
        """옛 값을 받는 사이에 다른 수집이 새 값을 받아 먼저 저장한다."""
        monkeypatch.setattr(server, "open", respond)
        response = respond(request, timeout)
        time.sleep(0.01)
        server.values[GDP] = [(*server.values[GDP][0][:-1], "new")]
        assert _collect(worldbank_data(GDP)).loaded == Loaded(received=1, added=1)
        return response

    monkeypatch.setattr(server, "open", overtaken)
    assert _collect(worldbank_data(GDP)).loaded == Loaded(received=1, unchanged=1)
    assert _query("SELECT value FROM worldbank_data") == [("new",)]
    # 먼저 시작한 수집이 나중에 저장됐다.
    assert _query(
        "SELECT p.collected_at = MIN(p.collected_at) OVER (), r.rowid FROM pieces p "
        "JOIN runs r ON r.run_id = p.run_id ORDER BY p.rowid"
    ) == [(0, 2), (1, 1)]


@pytest.mark.usefixtures("enabled")
def test_a_running_run_is_not_resumed(server: _WorldBank, monkeypatch: pytest.MonkeyPatch) -> None:
    """돌고 있는 수집을 다른 곳에서 이어받으려 해도, 돌고 있던 쪽은 끝까지 간다."""
    respond = server.open
    started: list[str] = []

    def interrupted(request: urllib.request.Request, timeout: float) -> _Response:
        monkeypatch.setattr(server, "open", respond)
        assert DataStore().last_unfinished() is None
        with pytest.raises(RunInUseError):
            resume(started[0])
        return respond(request, timeout)

    monkeypatch.setattr(server, "open", interrupted)
    plan = worldbank_data([POPULATION, GDP])
    result = collect(plan, on_start=started.append)
    assert (result.run_id, result.loaded) == (started[0], Loaded(received=5, added=5))
    assert server.requests == [(POPULATION, "1"), (GDP, "1")]


@pytest.mark.usefixtures("enabled")
def test_a_response_without_its_source_is_not_stored(server: _WorldBank) -> None:
    server.source = None
    with pytest.raises(ApiError, match="sourceid"):
        _collect(worldbank_data(GDP))
    assert _query("SELECT * FROM pieces") == []


@pytest.mark.usefixtures("enabled")
def test_an_empty_result_is_a_finished_piece(server: _WorldBank) -> None:
    server.values[GDP] = []
    server.source = None
    assert _collect(worldbank_data(GDP)).loaded == Loaded()
    assert _query("SELECT received FROM pieces") == [(0,)]


def test_a_disabled_connection_sends_and_stores_nothing(server: _WorldBank) -> None:
    with pytest.raises(ConnectionDisabledError):
        _collect(worldbank_data(GDP))
    assert server.requests == []
    assert _query("SELECT * FROM pieces") == []
    ((run_id,),) = _query("SELECT run_id FROM runs")
    (blocked,) = _requests()
    assert (blocked["result"], blocked["run_id"], blocked["piece_no"]) == ("blocked", run_id, 1)


@pytest.mark.usefixtures("enabled")
def test_the_audit_log_and_the_store_share_the_run_and_piece_numbers(server: _WorldBank) -> None:
    server.failing = {GDP}
    with pytest.raises(ApiConnectionError):
        _collect(worldbank_data([POPULATION, GDP]))
    ((run_id,),) = _query("SELECT run_id FROM runs")
    records = _requests()
    assert [(record["result"], record["piece_no"]) for record in records] == [
        ("sending", 1),
        ("received", 1),
        *[("sending", 2), ("failed", 2)] * 4,
    ]
    assert {(record["dataset"], record["run_id"]) for record in records} == {
        ("worldbank_data", run_id)
    }
    assert POPULATION not in json.dumps(records)
    assert AuditLog().verify().status == "ok"


@pytest.mark.usefixtures("enabled", "server")
def test_the_conditions_are_kept_with_the_run_and_the_pieces() -> None:
    _collect(worldbank_data([POPULATION, GDP], ["KOR", "USA"], date="2020:2021"))
    ((conditions,),) = _query("SELECT conditions FROM runs")
    shared = {"countries": ["KOR", "USA"], "date": "2020:2021"}
    assert json.loads(conditions) == {"indicators": [POPULATION, GDP], **shared}
    pieces = [json.loads(text) for (text,) in _query("SELECT conditions FROM pieces")]
    assert pieces == [{"indicator": POPULATION, **shared}, {"indicator": GDP, **shared}]


@pytest.mark.parametrize(
    "make",
    [
        lambda: worldbank_data([]),
        lambda: worldbank_data([POPULATION, "bad code"]),
        lambda: worldbank_data(POPULATION, "KOREA"),
        lambda: worldbank_data(POPULATION, date="2021:2020"),
        lambda: worldbank_data(POPULATION, date="2020", mrv=1),
        lambda: worldbank_data(POPULATION, source=0),
    ],
)
def test_wrong_conditions_are_refused_before_anything_starts(
    make: Callable[[], Plan], fresh_home: Path
) -> None:
    with pytest.raises(ValueError):
        make()
    assert not fresh_home.exists()
