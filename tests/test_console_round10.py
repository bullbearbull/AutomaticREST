"""명령 출력과 데이터셋 조건에서 찾은 버그의 회귀 테스트."""

from __future__ import annotations

import io
import json
import urllib.parse
import urllib.request
from typing import Any

import pytest

from automaticrest import outbound
from automaticrest.cli import main
from automaticrest.collect.client import ApiError
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.console import masked
from automaticrest.datasets import worldbank_data
from automaticrest.load import DataStore
from automaticrest.runner import collect, resume


class _Response(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200

    def __init__(self, body: bytes) -> None:
        """상태 코드 200과 본문을 담는다."""
        super().__init__(body)


class _Failed(io.BytesIO):
    """서비스가 돌려준 서버 오류 응답."""

    status = 500

    def __init__(self) -> None:
        """본문 없는 오류 답."""
        super().__init__(b"")


class _WorldBank:
    """요청한 지표의 행 하나를 돌려주는 세계은행 대역."""

    def __init__(self) -> None:
        """실패시킬 지표와 요청한 지표를 적어 둔다."""
        self.failing: set[str] = set()
        self.requests: list[str] = []

    def open(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        """요청한 지표 하나를 응답으로 돌려준다."""
        indicator = urllib.parse.urlsplit(request.full_url).path.rsplit("/", 1)[1]
        self.requests.append(indicator)
        if indicator in self.failing:
            return _Failed()
        row: dict[str, Any] = {
            "indicator": {"id": indicator, "value": "보기"},
            "country": {"id": "KR", "value": "Korea, Rep."},
            "countryiso3code": "KOR",
            "date": "2020",
            "value": 1,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        }
        meta = {"page": 1, "pages": 1, "total": 1, "sourceid": "2"}
        return _Response(json.dumps([meta, [row]]).encode())


@pytest.mark.parametrize("encoding", ["ascii", "cp949", "cp1252"])
def test_help_that_the_terminal_cannot_show_is_not_a_crash(
    encoding: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """도움말을 터미널 인코딩으로 쓸 수 없는 글자도 남기고 도움말을 보여 준다."""
    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding=encoding))
    with pytest.raises(SystemExit) as info:
        main(["collect", "--help"])
    assert info.value.code == 0
    text = raw.getvalue().decode(encoding)
    assert "usage: automaticrest collect" in text


def test_the_whitespace_around_a_date_is_trimmed_in_the_conditions() -> None:
    """`date` 앞뒤의 빈칸은 요청에만 쓰지 않고 조건에도 적지 않는다."""
    plan = worldbank_data(["SP.POP.TOTL", "NY.GDP.MKTP.CD"], ["KOR"], date=" 2020:2021 ")
    assert plan.conditions["date"] == "2020:2021"
    assert [piece.conditions["date"] for piece in plan.pieces] == ["2020:2021", "2020:2021"]


def test_a_run_with_a_spaced_date_can_be_resumed(monkeypatch: pytest.MonkeyPatch) -> None:
    """앞뒤에 빈칸이 있는 `date`로 멈춘 수집도 같은 조건으로 이어받을 수 있다."""
    server = _WorldBank()
    monkeypatch.setattr(outbound, "_OPENER", server)
    ConnectionStore().enable("worldbank")
    plan = worldbank_data(["SP.POP.TOTL", "NY.GDP.MKTP.CD"], ["KOR"], date=" 2020 ")
    server.failing.add("NY.GDP.MKTP.CD")
    with pytest.raises(ApiError):
        collect(plan)
    (record,) = DataStore().runs(10)
    server.failing.clear()
    result = resume(record.run_id)
    assert result.loaded.received == 1
    assert record.conditions["date"] == "2020"
    assert server.requests == ["SP.POP.TOTL", "NY.GDP.MKTP.CD", "NY.GDP.MKTP.CD"]


def test_a_shorter_key_does_not_leave_part_of_a_longer_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """짧은 키가 긴 키의 앞부분이어도 긴 키 전체를 가린다."""
    for connection in CONNECTIONS.values():
        if connection.key_env is not None:
            monkeypatch.delenv(connection.key_env, raising=False)
    monkeypatch.setenv("AUTOMATICREST_ECOS_API_KEY", "samplekey-0101")
    monkeypatch.setenv("AUTOMATICREST_OPENDART_API_KEY", "samplekey-0101-longer")
    assert masked("key=samplekey-0101-longer.") == "key=****."
