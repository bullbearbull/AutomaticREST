"""요청 한도 테스트 — 단위마다 세기, 기다리기와 멈추기, 이어서 세기, 내 키에 맞게 고치기."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from automaticrest import limits as limits_module
from automaticrest.connections import CONNECTIONS, Limits
from automaticrest.limits import (
    LimitError,
    LimitStore,
    RequestCounter,
    RequestLimitReached,
    usable,
)
from tests.conftest import FakeTime

KOREA = timezone(timedelta(hours=9))
DAY = 24 * 60 * 60


def _take(limits: Limits, count: int = 1, scope: str = "sample") -> None:
    for _ in range(count):
        RequestCounter().take(scope, limits, "보기")


def _send(name: str) -> None:
    """연결 하나에 요청을 보내는 것처럼 그 이름과 한도로 센다."""
    connection = CONNECTIONS[name]
    RequestCounter().take(connection.counted_as("/"), connection.limits, connection.title)


def _stopped(limits: Limits, scope: str = "sample") -> RequestLimitReached:
    """한도에 닿아 멈춘 오류."""
    with pytest.raises(RequestLimitReached) as info:
        _take(limits, scope=scope)
    return info.value


def test_the_limits_of_every_connection() -> None:
    assert {name: connection.limits for name, connection in CONNECTIONS.items()} == {
        "data.go.kr": Limits(second=1, day=10_000),
        "db": Limits(minute=60, day=10_000),
        "ecos": Limits(second=1),
        "edinet": Limits(second=1),
        "edinet_dl": Limits(second=1),
        "finlife": Limits(second=1, day=10_000),
        "fred": Limits(second=1, minute=120),
        "kosis": Limits(second=1, minute=200),
        "krx": Limits(second=1, day=10_000, korean_day=True),
        "law": Limits(second=1),
        "opendart": Limits(second=1, minute=1_000, day=20_000),
        "openfiscal": Limits(second=1, day=1_000),
        "sec": Limits(second=9),
        "sec_www": Limits(second=9),
        "twse": Limits(second=1),
        "worldbank": Limits(second=1),
    }


def test_both_sec_hosts_together_stay_within_eight_a_second(fake_time: FakeTime) -> None:
    started = fake_time.now = float(int(fake_time.now))
    sent = []
    for name in ("sec", "sec_www") * 6:
        _send(name)
        sent.append(fake_time.now - started)
    # 초당 9건의 90%를 둘이 함께 쓴다. 아홉 번째는 1초 뒤에 나간다.
    assert sent[:8] == [0.0] * 8
    assert sent[8:] == pytest.approx([1.0] * 4)


def test_the_portal_and_openfiscal_count_each_api_apart() -> None:
    path = "/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
    counted = {name: connection.counted_as(path) for name, connection in CONNECTIONS.items()}
    assert counted.pop("data.go.kr") == "data.go.kr/1613000/RTMSDataSvcAptTradeDev"
    assert counted.pop("openfiscal") == "openfiscal/1613000"
    # SEC의 두 연결은 합쳐서 셀 이름으로 돌아온다.
    assert counted.pop("sec_www") == counted.pop("sec") == "sec"
    assert counted == {name: name for name in counted}


@pytest.mark.parametrize(
    ("limit", "count"), [(1, 1), (2, 1), (10, 9), (200, 180), (10_000, 9_000), (20_000, 18_000)]
)
def test_nine_tenths_of_a_limit_are_used(limit: int, count: int) -> None:
    assert usable(limit) == count


def test_requests_wait_for_the_second_and_the_minute(fake_time: FakeTime) -> None:
    started = fake_time.now
    limits = Limits(second=1, minute=10)
    sent = []
    for _ in range(19):
        _take(limits)
        sent.append(fake_time.now - started)
    # 1분에 아홉 건까지다. 열 번째는 첫 요청에서 1분이 지나야 나간다.
    assert sent == pytest.approx([*range(9), *range(60, 69), 120])


@pytest.mark.parametrize(("unit", "seconds"), [("hour", 60 * 60), ("day", DAY)])
def test_requests_stop_at_the_hour_and_the_day(
    unit: str, seconds: int, fake_time: FakeTime
) -> None:
    started = fake_time.now = int(fake_time.now) + 0.25
    limits = replace(Limits(), **{unit: 10})  # type: ignore[arg-type]
    _take(limits, 9)
    fake_time.now += 100
    error = _stopped(limits)
    assert fake_time.slept == []
    assert error.retry_at is not None
    # 알려 주는 시각은 초 단위로 올린다.
    assert error.retry_at.timestamp() == started + seconds + 0.75
    assert "한도 10건 가운데 9건 보냄" in str(error)
    assert f"{error.retry_at.astimezone():%Y-%m-%d %H:%M:%S} 이후에" in str(error)
    # 멈춘 요청은 세지 않는다. 알려 준 시각이 되면 바로 보낼 수 있다.
    fake_time.now = error.retry_at.timestamp()
    _take(limits, 9)
    assert fake_time.slept == []
    _stopped(limits)


def test_a_stop_that_ends_within_a_minute_is_waited_for(fake_time: FakeTime) -> None:
    limits = Limits(hour=1)
    _take(limits)
    fake_time.now += 60 * 60 - 60
    _take(limits)
    assert fake_time.slept == pytest.approx([60])


def test_every_unit_is_kept_together(fake_time: FakeTime) -> None:
    limits = Limits(second=2, minute=3, hour=4, day=6)
    sent: list[float] = []
    while len(sent) < 10:
        try:
            _take(limits)
        except RequestLimitReached as exc:
            assert exc.retry_at is not None
            fake_time.now = exc.retry_at.timestamp()
        else:
            sent.append(fake_time.now)
    for seconds, count in ((1, 2), (60, 3), (60 * 60, 4), (DAY, 6)):
        for start in sent:
            assert len([at for at in sent if start <= at < start + seconds]) <= count


def test_a_korean_day_starts_at_midnight(fake_time: FakeTime) -> None:
    limits = Limits(day=10, korean_day=True)
    fake_time.now = datetime(2026, 12, 24, 23, 0, tzinfo=KOREA).timestamp()
    _take(limits, 9)
    error = _stopped(limits)
    assert error.retry_at == datetime(2026, 12, 25, tzinfo=KOREA)
    fake_time.now = error.retry_at.timestamp()
    _take(limits, 9)
    assert _stopped(limits).retry_at == datetime(2026, 12, 26, tzinfo=KOREA)


def test_each_scope_is_counted_apart() -> None:
    limits = Limits(day=1)
    _take(limits, scope="data.go.kr/1/a")
    _take(limits, scope="data.go.kr/1/b")
    _stopped(limits, "data.go.kr/1/a")


def test_a_unit_without_a_limit_is_not_counted(fake_time: FakeTime) -> None:
    _take(Limits(), 50)
    assert fake_time.slept == []


def test_a_pause_from_the_service_is_kept(fake_time: FakeTime) -> None:
    fake_time.now = float(int(fake_time.now))
    started = fake_time.now
    assert RequestCounter().pause("sample", 600) == started + 600
    error = _stopped(Limits(second=1))
    assert error.retry_at is not None
    assert error.retry_at.timestamp() == started + 600
    assert "넘었다고 답함" in str(error)
    fake_time.now += 570
    _take(Limits(second=1))
    assert fake_time.slept == pytest.approx([30])


def test_a_shorter_pause_does_not_shorten_a_longer_one(fake_time: FakeTime) -> None:
    fake_time.now = float(int(fake_time.now))
    until = RequestCounter().pause("sample", 600)
    fake_time.now += 100
    assert RequestCounter().pause("sample", 60) == until
    error = _stopped(Limits())
    assert error.retry_at is not None
    assert error.retry_at.timestamp() == until
    assert RequestCounter().pause("sample", 900) == fake_time.now + 900


def test_a_long_pause_ends_within_a_day(fake_time: FakeTime) -> None:
    assert RequestCounter().pause("sample", 10 * DAY) == fake_time.now + DAY


def test_a_pause_on_one_sec_host_stops_the_other(fake_time: FakeTime) -> None:
    """두 주소를 합쳐 세므로, 한쪽에서 멈춘 시간은 다른쪽에도 걸린다."""
    fake_time.now = float(int(fake_time.now))
    started = fake_time.now
    assert RequestCounter().pause(CONNECTIONS["sec"].counted_as("/"), 600) == started + 600
    error = _stopped(CONNECTIONS["sec_www"].limits, scope=CONNECTIONS["sec_www"].counted_as("/"))
    assert error.retry_at is not None
    assert error.retry_at.timestamp() == started + 600
    assert "넘었다고 답함" in str(error)


def test_a_pause_stops_only_the_connections_that_share_a_name(fake_time: FakeTime) -> None:
    RequestCounter().pause(CONNECTIONS["sec"].counted_as("/"), 600)
    for name in ("edinet", "edinet_dl", "krx", "twse"):
        _send(name)
    assert fake_time.slept == []


def test_a_clock_that_goes_back_does_not_block_for_long(fake_time: FakeTime) -> None:
    limits = Limits(day=1)
    fake_time.now += 365 * DAY
    _take(limits)
    RequestCounter().pause("sample", DAY)
    fake_time.now -= 365 * DAY
    error = _stopped(limits)
    assert error.retry_at is not None
    assert error.retry_at.timestamp() <= fake_time.now + DAY + 1
    fake_time.now = error.retry_at.timestamp()
    _take(limits)


def test_programs_share_one_count() -> None:
    code = (
        "from automaticrest.connections import Limits\n"
        "from automaticrest.limits import RequestCounter, RequestLimitReached\n"
        "count = 0\n"
        "try:\n"
        "    while True:\n"
        "        RequestCounter().take('sample', Limits(day=100), '보기')\n"
        "        count += 1\n"
        "except RequestLimitReached:\n"
        "    print(count)\n"
    )
    programs = [
        subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) for _ in range(4)
    ]
    counts = [int(program.communicate(timeout=60)[0]) for program in programs]
    assert sum(counts) == 90


def test_requests_at_the_same_moment_are_counted_one_by_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    look = limits_module._next_free

    def slow_look(db: sqlite3.Connection, scope: str, limits: Limits) -> tuple[float, str]:
        """남은 수를 본 뒤 적기 전까지의 틈을 넓힌다."""
        found = look(db, scope, limits)
        time.sleep(0.01)
        return found

    monkeypatch.setattr(limits_module, "_next_free", slow_look)

    def send(_: int) -> int:
        try:
            _take(Limits(day=10))
        except RequestLimitReached:
            return 0
        return 1

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(send, range(24))) == 9


def test_a_count_that_cannot_be_kept_is_an_error(fresh_home: Path) -> None:
    path = fresh_home / "config" / "requests.sqlite3"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database" * 100)
    with pytest.raises(LimitError, match="적지 못했습니다"):
        _take(Limits(second=1))


@pytest.mark.skipif(sys.platform == "win32", reason="Windows의 권한은 폴더를 따른다")
def test_the_files_are_only_for_my_account(fresh_home: Path) -> None:
    _take(Limits(second=1))
    LimitStore().save("krx", {"day": 1})
    for path in (fresh_home / "config" / "requests.sqlite3", fresh_home / "config/limits/krx.json"):
        assert path.stat().st_mode & 0o777 == 0o600


# 내 키에 맞게 고치기


def test_changed_units_are_kept_and_the_others_stay() -> None:
    store = LimitStore()
    assert store.get("krx") == CONNECTIONS["krx"].limits
    assert store.save("krx", {"day": 50_000}) == Limits(second=1, day=50_000, korean_day=True)
    assert store.save("krx", {"second": None, "hour": 5}) == LimitStore().get("krx")
    assert store.get("krx") == Limits(hour=5, day=50_000, korean_day=True)
    assert store.changed("krx") == {"day": 50_000, "second": None, "hour": 5}
    assert store.get("finlife") == CONNECTIONS["finlife"].limits
    assert store.reset("krx")
    assert not store.reset("krx")
    assert store.get("krx") == CONNECTIONS["krx"].limits


@pytest.mark.parametrize(
    "changes",
    [{"day": 0}, {"day": -1}, {"day": True}, {"day": 1.5}, {"day": "10"}, {"week": 1}],
    ids=str,
)
def test_a_wrong_limit_is_refused(changes: dict[str, int | None], fresh_home: Path) -> None:
    with pytest.raises(ValueError):
        LimitStore().save("krx", changes)
    assert not fresh_home.exists()


@pytest.mark.parametrize("name", ["", "example", "../krx"])
def test_unknown_names_are_rejected(name: str) -> None:
    for action in (LimitStore().get, LimitStore().reset):
        with pytest.raises(ValueError):
            action(name)


@pytest.mark.parametrize("content", ["", "[]", '{"day": 0}', '{"week": 1}', "\xff"])
def test_a_broken_limit_file_is_reported(content: str, fresh_home: Path) -> None:
    path = fresh_home / "config" / "limits" / "krx.json"
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="latin-1")
    with pytest.raises(LimitError, match="limit reset krx"):
        LimitStore().get("krx")
    assert LimitStore().reset("krx")
    assert LimitStore().get("krx") == CONNECTIONS["krx"].limits


def _refuse(*args: object, **kwargs: object) -> None:
    """파일을 쓰거나 지우려 하면 오류가 나게 한다. 어떤 운영체제에서든 같다."""
    raise OSError("기록할 수 없는 폴더")


def test_a_limit_that_cannot_be_saved_keeps_the_earlier_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = LimitStore()
    assert store.save("krx", {"day": 50_000}) == Limits(second=1, day=50_000, korean_day=True)
    monkeypatch.setattr(limits_module, "write_private", _refuse)
    with pytest.raises(LimitError, match=r"^요청 한도를 저장하지 못했습니다"):
        store.save("krx", {"hour": 5})
    # 저장하지 못하면 이전에 고친 수가 그대로 남는다.
    assert store.changed("krx") == {"day": 50_000}
    assert store.get("krx") == Limits(second=1, day=50_000, korean_day=True)


def test_a_limit_that_cannot_be_deleted_keeps_the_saved_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = LimitStore()
    assert store.save("krx", {"day": 50_000}) == Limits(second=1, day=50_000, korean_day=True)
    monkeypatch.setattr(Path, "unlink", _refuse)
    with pytest.raises(LimitError, match=r"^요청 한도를 되돌리지 못했습니다"):
        store.reset("krx")
    assert store.get("krx") == Limits(second=1, day=50_000, korean_day=True)
