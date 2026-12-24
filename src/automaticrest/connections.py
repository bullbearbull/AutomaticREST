"""연결 — 요청을 보낼 수 있는 외부 서비스의 목록과, 켜고 끈 상태."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.presets import (
    data_go_kr,
    ecos,
    finlife,
    fred,
    kosis,
    krx,
    law_go_kr,
    opendart,
    worldbank,
)
from automaticrest.settings import config_dir


@dataclass(frozen=True)
class Connection:
    """외부 서비스 하나. 이 연결로는 `host`에만 요청을 보낸다.

    API 키를 주소에 싣는 서비스는 그 자리를 적어 둔다. 조건에 실으면 `key_param`이 그 이름이고,
    경로에 실으면 `key_segment`가 경로를 `/`로 나눈 조각의 번호다(맨 앞의 빈 조각이 0번).
    """

    name: str
    title: str
    host: str
    key_param: str | None = None
    key_segment: int | None = None


def _connection(
    name: str,
    title: str,
    base_url: str,
    *,
    key_param: str | None = None,
    key_segment: int | None = None,
) -> Connection:
    """프리셋의 기본 주소에서 호스트를 꺼내 연결을 만든다."""
    host = urllib.parse.urlsplit(base_url).netloc
    return Connection(name, title, host, key_param, key_segment)


#: 연결 이름(프리셋의 `SERVICE`)으로 찾는 전체 목록.
CONNECTIONS: Mapping[str, Connection] = {
    connection.name: connection
    for connection in (
        _connection(
            data_go_kr.SERVICE,
            "공공데이터포털",
            data_go_kr.BASE_URL,
            key_param=data_go_kr.KEY_PARAM,
        ),
        # /api/<서비스>/<키>/json/kr/…
        _connection(ecos.SERVICE, "한국은행 ECOS", ecos.BASE_URL, key_segment=3),
        _connection(
            finlife.SERVICE,
            "금융감독원 금융상품 비교공시",
            finlife.BASE_URL,
            key_param=finlife.KEY_PARAM,
        ),
        _connection(fred.SERVICE, "FRED", fred.BASE_URL, key_param=fred.KEY_PARAM),
        _connection(kosis.SERVICE, "KOSIS", kosis.BASE_URL, key_param=kosis.KEY_PARAM),
        # 키를 요청 헤더로 보내므로 주소에는 키의 자리가 없다.
        _connection(krx.SERVICE, "KRX", krx.BASE_URL),
        _connection(
            law_go_kr.SERVICE, "국가법령정보", law_go_kr.BASE_URL, key_param=law_go_kr.KEY_PARAM
        ),
        _connection(opendart.SERVICE, "OpenDART", opendart.BASE_URL, key_param=opendart.KEY_PARAM),
        _connection(worldbank.SERVICE, "세계은행", worldbank.BASE_URL),
    )
}


def get_connection(name: str) -> Connection:
    """이름으로 연결을 찾는다. 목록에 없으면 `ValueError`."""
    connection = CONNECTIONS.get(name)
    if connection is None:
        raise ValueError(f"연결 이름은 {', '.join(CONNECTIONS)} 중 하나여야 합니다: {name!r}")
    return connection


class ConnectionStore:
    """연결을 켜고 끈 상태를 설정 폴더에 둔다.

    켠 연결마다 빈 파일 하나가 있고, 파일이 없으면 꺼진 것이다. 그래서 설치 직후에는 모든
    연결이 꺼져 있다. 파일을 열지 않고 있는지만 보므로, 수집하는 도중에도 끌 수 있다.
    켜고 끈 일은 감사 로그에 남긴다.
    """

    def __init__(self, folder: Path | None = None, *, audit: AuditLog | None = None) -> None:
        """상태를 두는 폴더(주지 않으면 설정 폴더 아래의 `connections`)와 감사 로그를 정한다."""
        self._folder = config_dir() / "connections" if folder is None else folder
        self._audit = AuditLog() if audit is None else audit

    def is_enabled(self, name: str) -> bool:
        """켜져 있는지 지금 상태를 읽는다. 읽을 수 없으면 꺼진 것으로 본다."""
        path = self._path(name)
        try:
            return path.is_file()
        except OSError:
            return False

    def enable(self, name: str) -> None:
        """연결을 켠다. 이미 켜져 있으면 그대로 둔다. 기록을 남기지 못하면 켜지 않는다."""
        path = self._path(name)
        if self.is_enabled(name):
            return
        self._audit.connection_change("enable", "changing", name)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        except OSError:
            self._audit.connection_change("enable", "failed", name)
            raise
        try:
            self._audit.connection_change("enable", "changed", name)
        except AuditLogError:
            path.unlink(missing_ok=True)
            raise

    def disable(self, name: str) -> None:
        """연결을 끈다. 이미 꺼져 있으면 그대로 둔다. 기록은 끈 뒤에 남긴다."""
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            return
        self._audit.connection_change("disable", "changed", name)

    def _path(self, name: str) -> Path:
        """연결 하나의 상태 파일 경로. 목록에 있는 이름만 받는다."""
        return self._folder / f"{get_connection(name).name}.enabled"
