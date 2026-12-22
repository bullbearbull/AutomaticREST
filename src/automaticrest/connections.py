"""연결 — 요청을 보낼 수 있는 외부 서비스의 목록과, 켜고 끈 상태."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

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
    """외부 서비스 하나. 이 연결로는 `host`에만 요청을 보낸다."""

    name: str
    title: str
    host: str


def _connection(name: str, title: str, base_url: str) -> Connection:
    """프리셋의 기본 주소에서 호스트를 꺼내 연결을 만든다."""
    return Connection(name, title, urllib.parse.urlsplit(base_url).netloc)


#: 연결 이름(프리셋의 `SERVICE`)으로 찾는 전체 목록.
CONNECTIONS: Mapping[str, Connection] = {
    connection.name: connection
    for connection in (
        _connection(data_go_kr.SERVICE, "공공데이터포털", data_go_kr.BASE_URL),
        _connection(ecos.SERVICE, "한국은행 ECOS", ecos.BASE_URL),
        _connection(finlife.SERVICE, "금융감독원 금융상품 비교공시", finlife.BASE_URL),
        _connection(fred.SERVICE, "FRED", fred.BASE_URL),
        _connection(kosis.SERVICE, "KOSIS", kosis.BASE_URL),
        _connection(krx.SERVICE, "KRX", krx.BASE_URL),
        _connection(law_go_kr.SERVICE, "국가법령정보", law_go_kr.BASE_URL),
        _connection(opendart.SERVICE, "OpenDART", opendart.BASE_URL),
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
    """

    def __init__(self, folder: Path | None = None) -> None:
        """상태를 두는 폴더를 정한다. 주지 않으면 설정 폴더 아래의 `connections`다."""
        self._folder = config_dir() / "connections" if folder is None else folder

    def is_enabled(self, name: str) -> bool:
        """켜져 있는지 지금 상태를 읽는다. 읽을 수 없으면 꺼진 것으로 본다."""
        path = self._path(name)
        try:
            return path.is_file()
        except OSError:
            return False

    def enable(self, name: str) -> None:
        """연결을 켠다."""
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def disable(self, name: str) -> None:
        """연결을 끈다. 이미 꺼져 있으면 그대로 둔다."""
        self._path(name).unlink(missing_ok=True)

    def _path(self, name: str) -> Path:
        """연결 하나의 상태 파일 경로. 목록에 있는 이름만 받는다."""
        return self._folder / f"{get_connection(name).name}.enabled"
