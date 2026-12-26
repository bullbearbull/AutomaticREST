"""API 키 보관 — 한 번 넣은 키를 설정 폴더에 두고, 수집할 때 꺼낸다."""

from __future__ import annotations

import os
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import ApiKey, CollectError, MissingApiKeyError
from automaticrest.connections import (
    CONNECTIONS,
    Connection,
    get_key_connection,
    with_particle,
)
from automaticrest.files import write_private
from automaticrest.settings import config_dir

#: 키에 쓸 수 있는 글자 — 빈칸이 아닌 ASCII 글자.
_KEY = re.compile(r"[!-~]{1,1000}", re.ASCII)


class KeyStoreError(CollectError):
    """보관한 키를 읽거나 쓰지 못했을 때. 글에는 키를 담지 않는다."""


@dataclass(frozen=True)
class FoundKey:
    """찾은 키와 찾은 곳."""

    key: ApiKey
    source: Literal["environment", "saved"]


class KeyStore:
    """연결마다 키를 하나씩 설정 폴더에 둔다. 키를 함께 쓰는 연결은 하나를 같이 넣고 지운다.

    키마다 파일이 하나 있고, 내 계정만 읽고 쓸 수 있다. 키를 넣고 지운 일은 감사 로그에
    남기지만 키의 값은 남기지 않는다.
    """

    def __init__(self, folder: Path | None = None, *, audit: AuditLog | None = None) -> None:
        """키를 두는 폴더(주지 않으면 설정 폴더 아래의 `keys`)와 감사 로그를 정한다."""
        self._folder = config_dir() / "keys" if folder is None else folder
        self._audit = AuditLog() if audit is None else audit

    def save(self, name: str, value: str) -> ApiKey:
        """키를 보관한다. 이미 있으면 바꾼다. 기록을 남기지 못하면 바꾸지 않는다.

        키가 필요 없는 연결이거나 키의 모양이 틀리면 `ValueError`다.
        """
        connection = get_key_connection(name)
        key = _checked(connection, value)
        path = self._path(connection)
        previous = self._read(connection)
        self._audit.key_change("set", "changing", connection.name)
        try:
            _write(path, key)
        except OSError as exc:
            self._audit.key_change("set", "failed", connection.name)
            raise KeyStoreError(f"키를 저장하지 못했습니다({type(exc).__name__}).") from None
        try:
            self._audit.key_change("set", "changed", connection.name)
        except AuditLogError:
            with suppress(OSError):
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, previous)
            raise
        return key

    def remove(self, name: str) -> bool:
        """보관한 키를 지운다. 지울 키가 없으면 거짓이다. 기록은 지운 뒤에 남긴다."""
        connection = get_key_connection(name)
        try:
            self._path(connection).unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise KeyStoreError(f"키를 지우지 못했습니다({type(exc).__name__}).") from None
        self._audit.key_change("remove", "changed", connection.name)
        return True

    def find(self, name: str) -> FoundKey | None:
        """환경 변수, 보관한 키의 차례로 찾는다. 없으면 `None`이다."""
        connection = get_key_connection(name)
        if connection.key_env is None:
            return None
        value = (os.environ.get(connection.key_env) or "").strip()
        if value:
            return FoundKey(ApiKey(value), "environment")
        saved = self._read(connection)
        return None if saved is None else FoundKey(saved, "saved")

    def require(self, name: str) -> str:
        """수집에 쓸 키의 값. 키가 필요 없는 연결이면 빈 글자, 없으면 `MissingApiKeyError`."""
        connection = get_key_connection(name)
        if connection.key_env is None:
            return ""
        found = self.find(name)
        if found is None:
            raise MissingApiKeyError(
                f"{connection.title} {with_particle(connection.key_label, '이가')} 없습니다. "
                f"터미널에서 automaticrest key set {connection.name} 명령으로 넣거나 "
                f"{connection.key_env} 환경 변수를 설정하세요."
            )
        return found.key.secret

    def all_values(self) -> list[str]:
        """지금 찾을 수 있는 모든 키의 값. 읽지 못하는 키는 건너뛴다."""
        values = []
        for name in CONNECTIONS:
            with suppress(KeyStoreError):
                found = self.find(name)
                if found is not None:
                    values.append(found.key.secret)
        return values

    def _read(self, connection: Connection) -> ApiKey | None:
        """보관한 키를 읽는다. 파일이 없으면 `None`이다."""
        try:
            value = self._path(connection).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise _unreadable(connection, type(exc).__name__) from None
        if _KEY.fullmatch(value) is None:
            raise _unreadable(connection, "모양이 다름")
        return ApiKey(value)

    def _path(self, connection: Connection) -> Path:
        """연결 하나의 키 파일 경로."""
        return self._folder / f"{connection.name}.key"


def _unreadable(connection: Connection, reason: str) -> KeyStoreError:
    """읽지 못한 키 파일의 오류. 다시 넣는 방법을 알려 준다."""
    return KeyStoreError(
        f"보관한 {connection.title} {with_particle(connection.key_label, '을를')} "
        f"읽지 못했습니다({reason}). "
        f"automaticrest key remove {connection.name} 명령으로 지운 뒤 다시 넣어 주세요."
    )


def _checked(connection: Connection, value: str) -> ApiKey:
    """앞뒤 공백을 떼고 키의 모양을 확인한다. 오류의 글에 값을 담지 않는다."""
    if connection.key_env is None or connection.client is None:
        raise ValueError(f"{connection.title} 연결에는 API 키가 필요 없습니다.")
    token = value.strip()
    if _KEY.fullmatch(token) is None:
        label = with_particle(connection.key_label, "은는")
        raise ValueError(f"{label} 빈칸 없는 영문, 숫자, 기호여야 합니다.")
    connection.client(token)
    return ApiKey(token)


def _write(path: Path, key: ApiKey) -> None:
    """내 계정만 쓰는 폴더에 내 계정만 읽고 쓰는 파일로 저장한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    write_private(path, f"{key.secret}\n")
