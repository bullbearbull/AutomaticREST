"""보내기 테스트 — 이 PC에서 형식대로 만든 서버를 켜고, 저장한 조각을 실제 HTTP로 보낸다."""

from __future__ import annotations

import http.client
import json
import random
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest import outbound, runner, sending
from automaticrest.audit import AuditLog
from automaticrest.catalog import CATALOG
from automaticrest.cli import _Watch, main
from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    CollectError,
    MissingApiKeyError,
)
from automaticrest.connections import ConnectionStore, check_address
from automaticrest.console import Output
from automaticrest.datasets import Dataset, Piece, Plan
from automaticrest.descriptions import DESCRIPTIONS
from automaticrest.keys import KeyStore
from automaticrest.load import DataStore
from automaticrest.outbound import ConnectionDisabledError
from automaticrest.sending import PieceSender, Sent, StandingSending, column_names
from tests.fake_database import TOKEN, FakeDatabase, running

DISCLOSURE = Dataset("opendart_disclosure", "opendart", key=("rcept_no", "corp_code"))
TRADES = Dataset("apt_trade", "data.go.kr", key=("lawd_cd", "deal_ymd"), unique=False)
START = datetime(2026, 12, 24, 9, 0, tzinfo=timezone(timedelta(hours=9)))

Row = dict[str, Any]


@pytest.fixture
def database() -> Iterator[FakeDatabase]:
    """켜 둔 서버와, 그 서버로 보내도록 켠 연결. 끝나면 형식에 맞지 않은 것이 없었는지 본다."""
    fake = FakeDatabase()
    with running(fake):
        _connect(fake)
        yield fake
    assert fake.problems == []


def _connect(fake: FakeDatabase) -> None:
    KeyStore().save("db", TOKEN)
    ConnectionStore().move("db", fake.address)
    ConnectionStore().enable("db")


def _row(number: int, name: str = "사업보고서", **more: object) -> Row:
    return {"rcept_no": f"2026{number:010}", "corp_code": "00126380", "report_nm": name, **more}


def _save(rows: Sequence[Row], minute: int = 0, dataset: Dataset = DISCLOSURE, **given: str) -> str:
    """조각 하나짜리 수집을 저장하고 그 번호를 돌려준다. `minute`은 받기 시작한 시각이다."""
    store = DataStore()
    run_id = f"run_{minute}"
    store.start_run(dataset, run_id, {}, 1)
    started = START + timedelta(minutes=minute)
    conditions = given or {"day": str(minute)}
    store.load_piece(dataset, run_id, 1, conditions, rows, collected_at=started)
    return run_id


def _send() -> list[Sent]:
    return list(PieceSender(DISCLOSURE).send_all())


def _plan(*pieces: Sequence[Row], dataset: Dataset = DISCLOSURE) -> Plan:
    """요청을 보내지 않고 정해 둔 행을 돌려주는 수집 계획."""

    def fetch(rows: Sequence[Row]) -> Callable[..., list[Row]]:
        return lambda *_args: list(rows)

    found = [Piece({"day": str(number)}, fetch(rows)) for number, rows in enumerate(pieces)]
    return Plan(dataset, {}, found)


def _collect(plan: Plan) -> list[Sent | CollectError]:
    """모으면서 이어서 보낸 결과."""
    told: list[Sent | CollectError] = []
    runner.collect(plan, on_send=told.append)
    return told


def _sorted(rows: Sequence[Row]) -> list[str]:
    return sorted(json.dumps(row, sort_keys=True) for row in rows)


def _assert_same(database: FakeDatabase, dataset: Dataset = DISCLOSURE) -> None:
    """서버의 표와 이 PC의 저장소에 같은 행이 있는지 본다."""
    assert _sorted(database.rows(dataset.name)) == _sorted(DataStore().rows(dataset))


def _query(sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(DataStore().path)) as db:
        return db.execute(sql).fetchall()


@pytest.fixture
def no_opendart_key(monkeypatch: pytest.MonkeyPatch) -> None:
    KeyStore().save("opendart", "a" * 40)


pytestmark = pytest.mark.usefixtures("no_opendart_key")


# 켜고 끄기


def test_nothing_is_sent_until_the_connection_is_on(fresh_home: Path) -> None:
    assert _collect(_plan([_row(1)])) == []
    assert _query("SELECT name FROM sqlite_master WHERE name = 'sendings'") == []
    KeyStore().save("db", TOKEN)
    with pytest.raises(ConnectionDisabledError, match="connection enable db"):
        _send()


def test_collecting_sends_each_piece(database: FakeDatabase, monkeypatch: Any) -> None:
    monkeypatch.setattr(sending, "SEND_EVERY", 0.0)
    told = _collect(_plan([_row(1), _row(2)], [_row(3)], [_row(3), _row(4, rm="정")]))
    assert told == [Sent(DISCLOSURE.name, 1)] * 3
    assert [len(batch) for batch in database.batches] == [1, 1, 1]
    assert len(database.rows(DISCLOSURE.name)) == 4
    _assert_same(database)


def test_pieces_are_gathered_between_sendings(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 느린 컴퓨터에서는 조각 250개를 저장하는 데 10초가 넘게 걸리기도 한다.
    monkeypatch.setattr(sending, "SEND_EVERY", 3600.0)
    told = _collect(_plan(*([_row(number)] for number in range(250))))
    # 첫 조각은 바로, 나머지는 끝난 뒤에 100개씩 보낸다.
    assert [len(batch) for batch in database.batches] == [1, 100, 100, 49]
    assert sum(sent.done for sent in told if isinstance(sent, Sent)) == 250
    _assert_same(database)


def test_collecting_goes_on_while_the_database_is_off() -> None:
    database = FakeDatabase()
    with running(database):
        _connect(database)
    # 첫 조각에서 보내지 못하면 쉬었다가, 끝날 때 한 번 더 해 본다.
    told = _collect(_plan([_row(1)], [_row(2)], [_row(3)]))
    assert [type(each) for each in told] == [ApiConnectionError] * 2
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"pending": 3}}
    with running(database):
        # 앞에서 보내지 못한 조각부터 차례로 간다.
        _collect(_plan([_row(4)]))
        assert [len(batch) for batch in database.batches] == [1, 3]
        _assert_same(database)
    assert database.problems == []


@pytest.mark.parametrize("reply", [(503, None), (500, {"ok": False}), (200, {"ok": True})])
def test_collecting_goes_on_when_the_answer_is_wrong(
    reply: tuple[int, dict[str, Any] | None], database: FakeDatabase
) -> None:
    database.failing = reply
    told = _collect(_plan([_row(1)], [_row(2)]))
    assert all(isinstance(each, ApiError) for each in told)
    assert told
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"pending": 2}}
    database.failing = None
    _send()
    _assert_same(database)


def test_a_failure_is_tried_again_later_each_time(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: now)
    database.failing = (503, None)
    store = DataStore()
    live = sending.LiveSending(PieceSender(DISCLOSURE), DISCLOSURE, store=store)
    _save([_row(1)])
    tried = []
    for second in range(2000):
        now = 1000.0 + second
        before = len(database.headers)
        live.piece_saved()
        if len(database.headers) > before:
            tried.append(second)
    assert tried == [0, 60, 180, 420, 900, 1500]
    database.failing = None
    now += 600
    live.piece_saved()
    _save([_row(2)], 1)
    live.piece_saved()
    assert len(database.batches) == 1
    now += 10
    live.piece_saved()
    assert len(database.batches) == 2


def test_a_waiting_dataset_is_asked_less_often(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: now)
    database.confirms_at_once = False
    live = sending.LiveSending(PieceSender(DISCLOSURE), DISCLOSURE, store=DataStore())
    _save([_row(1)])
    asked = []
    for second in range(1100):
        now = 1000.0 + second
        before = len(database.batches)
        live.piece_saved()
        if len(database.batches) > before:
            asked.append(second)
    assert asked == [0, 30, 90, 210, 450, 750, 1050]


def test_a_missing_token_does_not_stop_collecting(database: FakeDatabase) -> None:
    KeyStore().remove("db")
    told = _collect(_plan([_row(1)]))
    assert {type(each) for each in told} == {MissingApiKeyError}
    assert "automaticrest key set db" in str(told[0])
    assert database.headers == []


def test_a_wrong_token_tells_what_to_do(database: FakeDatabase) -> None:
    KeyStore().save("db", "wrongtoken")
    _save([_row(1)])
    with pytest.raises(ApiError, match="automaticrest key set db") as info:
        _send()
    assert (info.value.status, info.value.code) == (401, "not_authenticated")
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"pending": 1}}


def test_an_old_server_tells_to_check_it(database: FakeDatabase) -> None:
    database.failing = (404, None)
    _save([_row(1)])
    with pytest.raises(ApiError, match="서버의 판을 확인하세요"):
        _send()


# 같은 조각은 한 번만


def test_a_lost_answer_sends_the_same_piece_again(database: FakeDatabase) -> None:
    for minute in range(3):
        _save([_row(minute), _row(minute + 10)], minute)
    database.lost_replies = 1
    with pytest.raises(ApiConnectionError):
        _send()
    # 그 사이에 값이 바뀌고 칸이 늘어도, 이미 보낸 조각은 처음과 같은 내용으로 간다.
    _save([_row(0, "기재정정", pblntf_ty="A")], 5)
    _send()
    first, again = database.bodies[:2]
    assert _without_anchor(first) == _without_anchor(again)
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"loaded": 4}}
    _assert_same(database)


def _without_anchor(body: bytes) -> list[Any]:
    lines = [json.loads(line) for line in body.splitlines()]
    for line in lines:
        if isinstance(line, dict):
            del line["source"]["anchor"]
    return lines


def test_a_sent_piece_is_not_sent_again(database: FakeDatabase) -> None:
    _collect(_plan([_row(1)]))
    # 값이 같은 것을 다시 받으면 보낼 행이 없다.
    assert _collect(_plan([_row(1)])) == [Sent(DISCLOSURE.name)]
    assert _send() == []
    assert len(database.batches) == 1
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"loaded": 1, "empty": 1}}


def test_only_one_place_sends_a_dataset(database: FakeDatabase) -> None:
    with DataStore().sending(DISCLOSURE, 0.0) as mine:
        assert mine
        with DataStore().sending(DISCLOSURE, 0.0) as other:
            assert not other
        live = sending.LiveSending(PieceSender(DISCLOSURE), DISCLOSURE, store=DataStore())
        _save([_row(1)])
        live.piece_saved()
        assert database.batches == []
    live.piece_saved()
    assert len(database.batches) == 1


# 처음부터 보내기


def test_earlier_data_is_sent_from_the_beginning(database: FakeDatabase) -> None:
    _save([_row(1, "처음"), _row(2), _row(3)], 0)
    _save([_row(1, "고침")], 1)
    _save([_row(1, "또 고침", rm="코"), _row(4)], 2)
    assert _send() == [Sent(DISCLOSURE.name, 1), Sent(DISCLOSURE.name, 2)]
    assert [name for batch in database.batches for name, _ in batch] == ["run_0", "run_1", "run_2"]
    rows = [
        [json.loads(line) for line in body.splitlines() if line.startswith(b"[")]
        for body in database.bodies
    ]
    # 조각마다 그때의 값이 간다. 뒤에 생긴 칸은 비어 있다.
    assert [row[2:] for row in rows[0]] == [["처음", None], ["사업보고서", None], [*rows[0][2][2:]]]
    assert [row[2:] for row in rows[1]] == [
        ["고침", None],
        ["또 고침", "코"],
        ["사업보고서", None],
    ]
    _assert_same(database)


def test_everything_can_be_sent_to_another_database(database: FakeDatabase) -> None:
    for minute in range(3):
        _save([_row(1, f"{minute}번째"), _row(minute + 2)], minute)
    _send()
    other = FakeDatabase()
    with running(other):
        ConnectionStore().move("db", other.address)
        assert not ConnectionStore().is_enabled("db")
        ConnectionStore().enable("db")
        assert _send() == []
        DataStore().send_again(DISCLOSURE)
        _send()
        _assert_same(other)
        # 같은 서버로 다시 보내도 두 번 들어가지 않는다.
        DataStore().send_again(DISCLOSURE)
        _send()
        _assert_same(other)
    assert other.problems == []


def test_an_older_piece_saved_late_does_not_go_over_the_newer(database: FakeDatabase) -> None:
    _save([_row(1, "새것")], 5)
    _send()
    _save([_row(1, "옛것"), _row(2)], 1)
    _send()
    _assert_same(database)
    assert {row["report_nm"] for row in database.rows(DISCLOSURE.name)} == {"새것", "사업보고서"}


def test_pieces_with_the_same_conditions_go_one_after_another(database: FakeDatabase) -> None:
    for minute in range(4):
        _save([_row(minute)], minute, day="1" if minute else "0")
    _send()
    assert [len(batch) for batch in database.batches] == [1, 1, 1, 1]
    _assert_same(database)


# 사람의 확인을 기다리기


def test_a_new_table_waits_until_a_person_confirms(database: FakeDatabase) -> None:
    database.confirms_at_once = False
    for minute in range(3):
        _save([_row(minute)], minute)
    (sent,) = _send()
    assert sent.done == 0
    assert sent.waiting == "처음 보낸 자료라 표의 모양을 정해야 합니다"
    _send()
    # 기다리는 동안에는 맨 앞의 조각 하나만 보내 본다.
    assert database.batches == [[("run_0", 1)], [("run_0", 1)]]
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"waiting": 1, "pending": 2}}
    database.confirm()
    _send()
    assert [len(batch) for batch in database.batches[2:]] == [1, 2]
    _save([_row(9, new_column="값")], 9)
    (sent,) = _send()
    assert sent.waiting == "처음 보는 컬럼이 있어 표의 모양을 다시 정해야 합니다(컬럼: new_column)"
    database.confirm()
    _send()
    assert len(database.rows(DISCLOSURE.name)) == 4


# 켜 두기


class _Standing:
    """켜 둔 보내기를, 실제로 기다리지 않고 시각만 옮겨 가며 돌린다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.told: list[Sent | CollectError] = []
        monkeypatch.setattr("time.monotonic", lambda: self.now)
        datasets = {each.name: each for each in (DISCLOSURE, TRADES, *_OTHERS)}
        self._sending = StandingSending(datasets, on_send=self.told.append)

    def run(self, seconds: float) -> None:
        """이만큼 지날 때까지 돌린다."""
        until = self.now + seconds
        while self.now < until:
            self.now += self._sending.step()


_OTHERS = [Dataset(f"other_{number}", "opendart", key=("rcept_no",)) for number in range(9)]


@pytest.fixture
def standing(database: FakeDatabase, monkeypatch: pytest.MonkeyPatch) -> _Standing:
    return _Standing(monkeypatch)


def test_a_confirmed_dataset_goes_on_by_itself(database: FakeDatabase, standing: _Standing) -> None:
    database.confirms_at_once = False
    for minute in range(250):
        _save([_row(minute)], minute)
    standing.run(3600)
    # 확인을 기다리는 동안에는 맨 앞의 조각 하나로만, 점점 뜸하게 물어본다.
    assert {tuple(batch) for batch in database.batches} == {(("run_0", 1),)}
    assert len(database.batches) == 15
    assert [sent.waiting for sent in standing.told if isinstance(sent, Sent)] == [
        "처음 보낸 자료라 표의 모양을 정해야 합니다"
    ]
    database.confirm()
    standing.run(330)
    assert [len(batch) for batch in database.batches[15:]] == [1, 100, 100, 49]
    _assert_same(database)
    # 다 보냈으면 더 묻지 않고, 새로 모은 조각은 곧 보낸다.
    standing.run(3600)
    assert len(database.batches) == 19
    _save([_row(1, "기재정정")], 300)
    standing.run(60)
    assert len(database.batches) == 20
    _assert_same(database)


def test_a_new_column_waits_and_goes_on_by_itself(
    database: FakeDatabase, standing: _Standing
) -> None:
    _save([_row(1)])
    standing.run(60)
    database.confirms_at_once = False
    _save([_row(2, new_column="값")], 1)
    standing.run(600)
    assert len(database.rows(DISCLOSURE.name)) == 1
    database.confirm()
    standing.run(330)
    _assert_same(database)


def test_many_waiting_datasets_are_asked_apart(database: FakeDatabase, standing: _Standing) -> None:
    database.confirms_at_once = False
    for number, dataset in enumerate(_OTHERS):
        _save([_row(number)], number, dataset)
    standing.run(7200)
    asked = [batch[0][0] for batch in database.batches]
    # 모두 고르게 묻고, 하루로 치면 3,000번을 넘지 않는다.
    assert len(asked) * 12 < 3000
    counts = [asked.count(run_id) for run_id in set(asked)]
    assert len(counts) == len(_OTHERS)
    assert max(counts) - min(counts) <= 2
    # 하나를 확인하면 나머지에도 곧 다시 물어본다.
    database.confirm()
    standing.run(300 + 30 * len(_OTHERS))
    assert DataStore().sending_counts() == {each.name: {"loaded": 1} for each in _OTHERS}


def test_the_others_go_while_one_waits_or_is_refused(
    database: FakeDatabase, standing: _Standing
) -> None:
    for minute in range(3):
        _save([_row(minute)], minute, _OTHERS[minute])
    store = DataStore()
    store.start_run(TRADES, "run_trades", {}, 9)
    store.load_piece(TRADES, "run_trades", 9, {}, [_trade("1")], collected_at=START)
    error = {"code": "out_of_scope", "message": "토큰에 없는 표입니다."}
    database.forced = {9: {"error": error}}
    standing.run(3600)
    counts = store.sending_counts()
    assert counts.pop(TRADES.name) == {"pending": 1}
    assert set(map(str, counts.values())) == {"{'loaded': 1}"}
    # 같은 까닭은 한 번만 알리고, 점점 뜸하게 다시 해 본다.
    assert sum(isinstance(each, ApiError) for each in standing.told) == 1
    assert sum(("run_trades", 9) in batch for batch in database.batches) == 9
    database.forced = {}
    standing.run(630)
    _assert_same(database, TRADES)


def test_standing_goes_on_after_the_database_was_off(
    database: FakeDatabase, standing: _Standing
) -> None:
    _save([_row(1)])
    database.failing = (503, None)
    standing.run(3600)
    assert len(database.headers) == 9
    assert [type(each) for each in standing.told] == [ApiError]
    database.failing = None
    standing.run(630)
    _assert_same(database)
    # 다시 꺼지면 다시 알린다.
    database.failing = (503, None)
    _save([_row(2)], 1)
    standing.run(60)
    assert [type(each) for each in standing.told] == [ApiError, Sent, ApiError]


def test_standing_waits_while_the_connection_is_off(
    database: FakeDatabase, standing: _Standing
) -> None:
    _save([_row(1)])
    ConnectionStore().disable("db")
    standing.run(600)
    assert (database.headers, standing.told) == ([], [])
    ConnectionStore().enable("db")
    standing.run(60)
    _assert_same(database)


def test_standing_leaves_a_dataset_another_place_is_sending(
    database: FakeDatabase, standing: _Standing
) -> None:
    _save([_row(1)])
    with DataStore().sending(DISCLOSURE, 0.0):
        standing.run(120)
    assert database.batches == []
    standing.run(60)
    _assert_same(database)


def test_the_watch_command_sends_until_it_is_stopped(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database.confirms_at_once = False
    database.notes = [{"message": "토큰의 기한이 3일 남았습니다."}]
    _save([_row(1)])
    ConnectionStore().disable("db")
    rests: list[float] = []

    def rest(seconds: float) -> None:
        rests.append(seconds)
        if len(rests) == 1:
            ConnectionStore().enable("db")
        elif len(rests) == 2:
            database.confirm()
            monkeypatch.setattr(sending, "ASK_APART", 0.0)
        elif len(rests) == 6:
            raise KeyboardInterrupt

    monkeypatch.setattr(sending, "FIRST_ASK", 0.0)
    monkeypatch.setattr(sending, "ASK_APART", 0.0)
    monkeypatch.setattr("automaticrest.cli.time.sleep", rest)
    assert main(["db", "watch"]) == 130
    _assert_same(database)
    output = capsys.readouterr()
    assert output.out == ""
    lines = [line[20:] for line in output.err.splitlines()]
    assert lines[:2] == [
        "보내기를 켰습니다. Ctrl+C를 누르면 멈춥니다.",
        "연결이 꺼져 있습니다. automaticrest connection enable db로 켜면 보냅니다.",
    ]
    assert lines[2].endswith("데이터베이스 화면에서 확인하면 저절로 이어서 보냅니다.")
    assert "데이터베이스로 보냄: opendart_disclosure 조각 1개" in lines
    assert sum("기한이 3일" in line for line in lines) == 1


@pytest.mark.parametrize("state", ["rolled_back", "refused"])
def test_a_piece_the_database_keeps_out_is_finished(state: str, database: FakeDatabase) -> None:
    database.forced = {1: {"state": state, "reasons": [], "columns": [], "report": None}}
    _save([_row(1)])
    assert _send() == [Sent(DISCLOSURE.name, 1)]
    assert _send() == []


def test_rows_left_out_by_the_database_are_told(database: FakeDatabase) -> None:
    report = {"rejected": {"not_null_violation": 2, "cast_error": 1}}
    database.forced = {1: {"state": "loaded", "report": report}}
    database.notes = [{"code": "token_expiring", "message": "토큰의 기한이 3일 남았습니다."}]
    _save([_row(1)])
    notes = ["토큰의 기한이 3일 남았습니다."]
    assert _send() == [Sent(DISCLOSURE.name, 1, left_out=3, notes=notes)]


# 받지 않은 조각


def test_a_refused_piece_does_not_lose_the_others(database: FakeDatabase) -> None:
    _save([_row(0)])
    _send()
    pieces = [[_row(number)] for number in range(1, 4)]
    error = {"code": "unavailable", "message": "잠시 바쁩니다.", "what_to_do": "", "retry": "later"}
    database.forced = {2: {"error": error}}
    ConnectionStore().disable("db")
    _collect(_plan(*pieces))
    ConnectionStore().enable("db")
    with pytest.raises(ApiError, match="잠시 바쁩니다"):
        _send()
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"loaded": 3, "pending": 1}}
    database.forced = {}
    _send()
    _assert_same(database)


def test_a_conflict_is_kept_and_told(database: FakeDatabase) -> None:
    error = {"code": "conflict", "message": "내용이 다릅니다.", "what_to_do": "확인하세요."}
    database.forced = {1: {"error": {**error, "where": "source.piece_no"}}}
    _save([_row(1)])
    (sent,) = _send()
    assert [(each.status, each.message) for each in sent.problems] == [
        ("conflict", "내용이 다릅니다. 확인하세요.")
    ]
    assert _send() == []


def test_a_conflict_about_the_server_is_sent_again(database: FakeDatabase) -> None:
    error = {"code": "conflict", "message": "확정하지 않은 자료가 너무 많습니다."}
    database.forced = {1: {"error": {**error, "where": "source.dataset"}}}
    _save([_row(1)])
    with pytest.raises(ApiError, match="너무 많습니다"):
        _send()
    database.forced = {}
    _send()
    _assert_same(database)


@pytest.mark.parametrize(
    "answer",
    [
        {"state": "open"},
        {"state": "new_state"},
        {"state": "loaded", "piece_no": 7},
        {"state": "loaded", "run_id": None},
    ],
)
def test_an_unknown_answer_is_not_taken_as_done(
    answer: dict[str, Any], database: FakeDatabase
) -> None:
    database.forced = {1: answer}
    _save([_row(1)])
    with pytest.raises(ApiError, match="알아볼 수 없습니다"):
        _send()
    assert DataStore().sending_counts() == {DISCLOSURE.name: {"pending": 1}}


def test_a_request_that_is_too_large_is_split(database: FakeDatabase) -> None:
    _save([_row(0)])
    _send()
    names = [f"{number * 7919 % 100003:05}" * 40 for number in range(40)]
    for minute, name in enumerate(names, start=1):
        _save([_row(minute, name)], minute)
    database.most_bytes = 1500
    _send()
    assert len(database.batches) > 3
    _assert_same(database)


@pytest.mark.parametrize("told_by", ["database", "sender"])
def test_a_piece_that_is_too_large_is_set_aside(
    told_by: str, database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    if told_by == "sender":
        monkeypatch.setattr(sending, "MAX_BODY_BYTES", 1500)
    else:
        database.most_bytes = 1500
    _save([_row(1, "".join(chr(0xAC00 + n * 7919 % 11172) for n in range(3000)))], 0)
    _save([_row(2)], 1)
    first, second = _send()
    assert [each.status for each in first.problems] == ["too_large"]
    assert second.done == 1
    assert [row["rcept_no"] for row in database.rows(DISCLOSURE.name)] == ["20260000000002"]


def test_rows_are_split_over_requests_by_size(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save([_row(0)])
    _send()
    monkeypatch.setattr(sending, "MAX_ROW_BYTES", 100)
    for minute in range(1, 6):
        _save([_row(minute)], minute)
    _send()
    assert [len(batch) for batch in database.batches] == [1, 2, 2, 1]


# 묶음으로 바꾸는 데이터셋


def _trade(amount: str, month: str = "202511", **more: str) -> Row:
    return {"lawd_cd": "11110", "deal_ymd": month, "amount": amount, **more}


def _trades(rows: Sequence[Row], minute: int) -> str:
    return _save(rows, minute, dataset=TRADES)


def _send_trades() -> list[Sent]:
    return list(PieceSender(TRADES).send_all())


def _amounts(body: bytes) -> list[list[Any]]:
    """본문에 담긴 조각마다, 행의 달과 금액."""
    found: list[list[Any]] = []
    for line in map(json.loads, body.splitlines()):
        if isinstance(line, dict):
            found.append([])
        else:
            found[-1].append((line[1][-2:], line[2]))
    return found


def test_a_group_goes_with_all_of_its_rows(database: FakeDatabase) -> None:
    october = _trade("7", "202510")
    _trades([_trade("1"), _trade("1"), _trade("2"), october], 0)
    # 한 행만 바뀐 묶음, 행이 빠지기만 한 묶음, 그대로인 묶음.
    _trades([_trade("1"), _trade("1"), _trade("3"), october], 1)
    _trades([_trade("1"), _trade("3")], 2)
    _trades([_trade("3"), _trade("1")], 3)
    _send_trades()
    sent = [piece for body in database.bodies for piece in _amounts(body)]
    assert sent == [
        [("10", "7"), ("11", "1"), ("11", "1"), ("11", "2")],
        [("11", "1"), ("11", "1"), ("11", "3")],
        [("11", "1"), ("11", "3")],
    ]
    _assert_same(database, TRADES)
    assert DataStore().sending_counts() == {TRADES.name: {"loaded": 3, "empty": 1}}


def test_a_group_tells_how_it_is_replaced(database: FakeDatabase) -> None:
    _trades([_trade("1")], 0)
    _send_trades()
    (table,) = json.loads(database.bodies[0].splitlines()[0])["tables"]
    assert table["increment_mode"] == "replace"
    assert table["upsert_keys"] == ["lawd_cd", "deal_ymd"]
    assert table["primary_key"] == []


def test_a_lost_answer_sends_the_same_group_again(database: FakeDatabase) -> None:
    _trades([_trade("1"), _trade("2")], 0)
    _trades([_trade("1"), _trade("3")], 1)
    database.lost_replies = 1
    with pytest.raises(ApiConnectionError):
        _send_trades()
    # 그 사이에 묶음이 바뀌고 칸이 늘어도, 이미 보낸 조각은 처음과 같은 내용으로 간다.
    _trades([_trade("4", cancelled="O")], 2)
    _send_trades()
    first, again = database.bodies[:2]
    assert _without_anchor(first) == _without_anchor(again)
    _assert_same(database, TRADES)


def test_groups_with_the_same_conditions_go_together(database: FakeDatabase) -> None:
    for minute in range(4):
        _save([_trade(str(minute))], minute, dataset=TRADES, deal_ymd="202511")
    _send_trades()
    assert [len(batch) for batch in database.batches] == [1, 3]
    _assert_same(database, TRADES)


def test_a_group_saved_late_does_not_go_over_the_newer(database: FakeDatabase) -> None:
    _trades([_trade("5")], 5)
    _send_trades()
    _trades([_trade("1"), _trade("2"), _trade("3", "202510")], 1)
    _send_trades()
    assert _amounts(database.bodies[1]) == [[("10", "3")]]
    _assert_same(database, TRADES)


@pytest.mark.parametrize("seed", range(5))
def test_every_piece_can_be_made_again(database: FakeDatabase, seed: int) -> None:
    """조각을 되는대로 저장하며 그때의 묶음을 적어 두고, 나중에 꺼낸 것과 하나씩 견준다."""
    pick = random.Random(seed)
    store = DataStore()
    expected: dict[str, list[str]] = {}
    before: dict[str, list[str]] = {}
    for turn in range(60):
        run_id = f"run_{turn}"
        rows = [
            _trade(str(pick.randrange(3)), f"2025{month:02}", **pick.choice([{}, {"floor": "2"}]))
            for month in pick.sample(range(1, 7), 3)
            for _ in range(pick.randrange(1, 5))
        ]
        started = START + timedelta(minutes=pick.randrange(60))
        store.start_run(TRADES, run_id, {}, 1)
        store.load_piece(TRADES, run_id, 1, {"turn": turn}, rows, collected_at=started)
        after: dict[str, list[str]] = {}
        for row in store.rows(TRADES):
            text = json.dumps([row["amount"], row.get("floor")])
            after.setdefault(str(row["deal_ymd"]), []).append(text)
        after = {month: sorted(group) for month, group in after.items()}
        expected[run_id] = sorted(
            month + text
            for month, group in after.items()
            if group != before.get(month)
            for text in group
        )
        before = after
        if pick.random() < 0.2:
            _send_trades()
            _assert_same(database, TRADES)
    store.send_again(TRADES)
    made = {
        piece.run_id: sorted(
            str(row["deal_ymd"]) + json.dumps([row["amount"], row.get("floor")])
            for row in piece.rows
        )
        for piece in store.unsent(TRADES, 100, careful=False)
    }
    assert made == expected
    _send_trades()
    _assert_same(database, TRADES)


# 묶음의 모양


def test_a_long_condition_is_sent_as_a_hash(database: FakeDatabase) -> None:
    _save([_row(1)], corp_codes=",".join(f"{number:08}" for number in range(100)))
    _send()
    source = json.loads(database.bodies[0].splitlines()[0])["source"]
    assert source["slice"].startswith("sha256:")
    assert len(source["slice"]) == 71


def test_the_bundle_tells_where_the_rows_came_from(database: FakeDatabase) -> None:
    _save([_row(1, rm=None)], bgn_de="20261201", a="한글")
    _send()
    bundle, row = [json.loads(line) for line in database.bodies[0].splitlines()]
    assert row == ["20260000000001", "00126380", "사업보고서", None]
    assert bundle["notes"].startswith("OpenDART.")
    source = bundle["source"]
    assert source["slice"] == '{"a":"한글","bgn_de":"20261201"}'
    assert source["collected_at"] == "2026-12-24T00:00:00.000+00:00"
    (table,) = bundle["tables"]
    assert table["target_table"] == "opendart_disclosure"
    assert table["primary_key"] == table["upsert_keys"] == ["rcept_no", "corp_code"]
    assert [column["nullable"] for column in table["columns"]] == [False, False, True, True]


def test_names_and_meanings_go_before_the_data(database: FakeDatabase) -> None:
    database.confirms_at_once = False
    _save([_row(1)])
    _save([_trade("1")], 1, dataset=TRADES)
    _send()
    _send_trades()
    ((before, told),) = database.described
    assert (before, told["dataset"], told["target"]) == (0, DISCLOSURE.name, DISCLOSURE.name)
    assert (told["label"], told["row_meaning"]) == ("공시 목록", "회사 한 곳의 공시 한 건")
    columns = {column["name"]: column for column in told["columns"]}
    assert columns["report_nm"]["label"] == "보고서명"
    # 확인을 기다리는 동안에는 새로 켤 때 다시 알리고, 확인한 뒤에는 알리지 않는다.
    _send()
    assert len(database.described) == 2
    database.confirm()
    PieceSender(DISCLOSURE).send()
    _save([_row(2)], 2)
    _send()
    assert len(database.described) == 3
    _assert_same(database)


def test_a_new_column_is_described_when_it_waits(database: FakeDatabase) -> None:
    _save([_row(1)])
    _send()
    database.confirms_at_once = False
    database.described = []
    _save([_row(2, rm="정")], 1)
    (sent,) = _send()
    assert sent.waiting
    assert len(database.described) == 1


@pytest.mark.parametrize("status", [404, 405])
def test_a_server_that_takes_no_descriptions_gets_only_the_data(
    status: int, database: FakeDatabase
) -> None:
    database.refuses_descriptions = (status, {"ok": False, "error": {"code": "not_found"}})
    _save([_row(1)])
    assert _send() == [Sent(DISCLOSURE.name, 1)]
    _assert_same(database)


def test_a_refused_description_does_not_stop_the_data(database: FakeDatabase) -> None:
    error = {"code": "conflict", "message": "설명을 받아 둔 데이터가 너무 많습니다."}
    database.refuses_descriptions = (409, {"ok": False, "error": error})
    _save([_row(1)])
    (sent,) = _send()
    assert sent.done == 1
    (note,) = sent.notes
    assert note.startswith("opendart_disclosure의 이름과 뜻은 받지 않았습니다.")
    assert "너무 많습니다" in note


@pytest.mark.parametrize("name", DESCRIPTIONS)
def test_every_description_can_be_sent(name: str, database: FakeDatabase) -> None:
    dataset, described = CATALOG[name].dataset, DESCRIPTIONS[name]
    row = dict.fromkeys(described.columns, "1")
    _save([row], dataset=dataset)
    list(PieceSender(dataset).send_all())
    ((_, told),) = database.described
    names = [column["name"] for column in told["columns"]]
    assert names == list(described.columns)
    assert all(column["label"] for column in told["columns"])
    # 행을 가르는 열쇠는 글자로 두고, 정정될 때 달라진다고 적지 않는다.
    for key in dataset.key:
        assert described.columns[key].type == "text"
        assert key not in described.renewed
    assert not (dataset.unique and described.renewed)


def test_names_become_names_a_database_can_use() -> None:
    names = ["STAT_CODE", "elementId", "公司代號", "2026", "법령ID", "a.b", "a_b", "x" * 80, "__"]
    found = column_names(names)
    assert found[:2] == ["stat_code", "element_id"]
    assert found[3] == "c_2026"
    assert found[5] == "a_b"
    assert found[6].startswith("a_b_")
    assert len(set(found)) == len(found)
    assert all(len(name) <= 63 and name[0].isalpha() and name.isascii() for name in found)
    # 뒤에 칸이 늘어도 앞의 이름은 그대로다.
    assert column_names([*names, "stat_code"])[:-1] == found


# 주소와 감사 로그


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://db.example.com", "https://db.example.com"),
        ("https://DB.example.com:8443/", "https://db.example.com:8443"),
        ("http://localhost:8710", "http://localhost:8710"),
        (" http://127.0.0.1:9000\n", "http://127.0.0.1:9000"),
        ("http://[::1]:8710", "http://[::1]:8710"),
    ],
)
def test_an_address_is_kept_in_one_form(text: str, expected: str) -> None:
    assert check_address(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "localhost:8710",
        "http://db.example.com",
        "http://192.168.0.10:8710",
        "http://localhost.example.com",
        "http://localhost@example.com",
        "https://user:secret@db.example.com",
        "https://db.example.com/v1",
        "https://db.example.com?a=1",
        "https://db.example.com:99999",
        "ftp://localhost",
        "https://db example.com",
    ],
)
def test_other_addresses_are_refused(text: str) -> None:
    with pytest.raises(ValueError) as info:
        check_address(text)
    assert "secret" not in str(info.value)


def test_another_address_turns_the_connection_off() -> None:
    store = ConnectionStore()
    store.enable("db")
    store.move("db", "http://localhost:8710")
    assert store.is_enabled("db")
    store.move("db", "http://localhost:9000")
    assert (store.is_enabled("db"), store.address("db")) == (False, "http://localhost:9000")
    with pytest.raises(ValueError, match="바꿀 수 없습니다"):
        store.move("opendart", "https://example.com")


def test_a_broken_address_stops_only_the_sending(database: FakeDatabase, fresh_home: Path) -> None:
    (fresh_home / "config" / "connections" / "db.address").write_text("http://evil.example\n")
    error, _again = _collect(_plan([_row(1)]))
    assert "automaticrest db address" in str(error)
    assert len(DataStore().rows(DISCLOSURE)) == 1


def test_a_redirect_is_not_followed(database: FakeDatabase) -> None:
    database.failing = (307, None)
    _save([_row(1)])
    with pytest.raises(ApiError, match="HTTP 307"):
        _send()
    assert len(database.headers) == 1


def test_a_proxy_is_not_used_for_this_computer(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    _save([_row(1)])
    assert _send() == [Sent(DISCLOSURE.name, 1)]


def test_the_log_keeps_the_sending_without_what_was_sent(
    database: FakeDatabase, fresh_home: Path
) -> None:
    _save([_row(1, "눈에띄는이름")], keyword="눈에띄는조건")
    _send()
    read = AuditLog().read(100)
    records = [json.loads(record.body) for record in read]
    requests = [record for record in records if record["action"] == "request"]
    # 이름과 뜻을 알리는 요청과, 조각을 보내는 요청이다.
    assert [record["result"] for record in requests] == ["sending", "received"] * 2
    assert {record["connection"] for record in requests} == {"db"}
    assert requests[0]["sent_bytes"] > 0
    kept = b"".join(path.read_bytes() for path in (fresh_home / "audit").iterdir())
    for text in ("눈에띄는이름", "눈에띄는조건", TOKEN, "/v1/batches"):
        assert text.encode() not in kept
    # 보낼 때마다 그때까지의 기록이 어디에서 끝났는지 함께 맡긴다.
    (anchor,) = database.anchors
    assert anchor is not None
    assert anchor["seq"] == max(record.seq for record in read) - len(requests)
    assert main(["audit", "verify"]) == 0


def test_a_broken_answer_is_a_connection_error(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Broken:
        def open(self, *_args: object, **_kwargs: object) -> None:
            raise http.client.BadStatusLine("?")

    monkeypatch.setattr(outbound, "_LOCAL_OPENER", _Broken())
    _save([_row(1)])
    with pytest.raises(ApiConnectionError, match="도중에 끊겼습니다"):
        _send()


# 명령


def test_the_commands_from_setting_up_to_sending(
    database: FakeDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    _save([_row(1)], 0)
    _save([{"lawd_cd": "11110", "deal_ymd": "202511", "amount": "1"}], 1, dataset=TRADES)
    database.confirms_at_once = False
    assert main(["db", "send"]) == 0
    output = capsys.readouterr()
    names = ("apt_trade", "opendart_disclosure")
    assert output.out == "".join(f"{name}: 조각 0개를 보냈습니다.\n" for name in names)
    assert output.err.count("처음 보낸 자료라") == 2
    assert main(["db", "status"]) == 0
    text = capsys.readouterr().out
    assert f"연결: 켜짐, {database.address}" in text
    assert f"****{TOKEN[-4:]}" in text
    assert "보낼 조각 1  보낸 조각 0" in text
    assert "서버에서 확인을 기다림: 처음 보낸 자료라" in text
    database.confirm()
    assert main(["db", "send", "opendart_disclosure", "--json"]) == 0
    (found,) = json.loads(capsys.readouterr().out)["datasets"]
    assert (found["dataset"], found["done"], found["waiting"]) == ("opendart_disclosure", 1, "")
    assert main(["db", "send", "--from-start"]) == 0
    assert "조각 1개를 보냈습니다" in capsys.readouterr().out
    assert main(["db", "status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["has_token"]
    assert {each["dataset"]: (each["left"], each["done"]) for each in status["datasets"]} == {
        "opendart_disclosure": (0, 1),
        "apt_trade": (0, 1),
    }


def test_a_refused_dataset_does_not_stop_the_others(
    database: FakeDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    error = {"code": "invalid_request", "message": "묶음마다 바꾸는 것은 아직 받지 않습니다."}
    store = DataStore()
    store.start_run(TRADES, "run_trades", {}, 9)
    store.load_piece(TRADES, "run_trades", 9, {}, [_trade("1")], collected_at=START)
    _save([_row(1)], 1)
    database.forced = {9: {"error": error}}
    assert main(["db", "send"]) == 1
    output = capsys.readouterr()
    assert "서버가 받지 않은 조각이 있습니다: apt_trade" in output.err
    assert "opendart_disclosure: 조각 1개를 보냈습니다." in output.out
    database.forced = {}
    assert main(["db", "send"]) == 0
    _assert_same(database, TRADES)


def test_the_commands_before_setting_up(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["db", "status"]) == 0
    assert "연결: 꺼짐, http://localhost:8710" in capsys.readouterr().out
    assert main(["db", "send"]) == 0
    assert "보낼 데이터가 없습니다" in capsys.readouterr().out
    _save([_row(1)])
    assert main(["db", "send"]) == 4
    KeyStore().save("db", TOKEN)
    assert main(["db", "send"]) == 3
    capsys.readouterr()
    assert main(["db", "address", "http://db.example.com"]) == 2
    assert "https" in capsys.readouterr().err
    ConnectionStore().enable("db")
    assert main(["db", "address", "https://db.example.com"]) == 0
    output = capsys.readouterr()
    assert output.out == "https://db.example.com\n"
    assert "주소가 바뀌어 연결을 껐습니다" in output.err


def test_collecting_tells_what_was_sent(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database.failing = (503, {"error": {"message": f"토큰 {TOKEN}이 늦습니다."}})
    monkeypatch.setattr(sending, "FIRST_PAUSE", 0.0)
    plan = _plan([_row(1)], [_row(2)], [_row(3)])
    watch = _Watch(Output(as_json=False), 3)
    runner.collect(plan, on_send=watch.report_send)
    error = capsys.readouterr().err
    assert error.count("데이터베이스로 보내지 못했습니다") == 1
    assert TOKEN not in error
    database.failing = None
    runner.collect(_plan([_row(4)]), on_send=watch.report_send)
    assert "데이터베이스로 보냄: opendart_disclosure 조각 3개" in capsys.readouterr().err
