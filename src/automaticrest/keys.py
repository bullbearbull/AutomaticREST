"""API 키 보관 — 맥에서는 키체인에, 다른 곳에서는 설정 폴더의 파일에 두고, 수집할 때 꺼낸다."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, Protocol

from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import ApiKey, CollectError, MissingApiKeyError
from automaticrest.connections import (
    CONNECTIONS,
    Connection,
    get_key_connection,
    with_particle,
)
from automaticrest.files import lock_file, write_private
from automaticrest.keychain import KeychainError, KeychainLockedError, Vault, open_keychain
from automaticrest.settings import config_dir

#: 키에 쓸 수 있는 글자 — 빈칸이 아닌 ASCII 글자.
_KEY = re.compile(r"[!-~]{1,1000}", re.ASCII)
_MAX_MEMO = 200
#: 다른 프로그램이 키를 바꾸는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 10.0
#: 이 프로그램이 지금까지 다룬 키의 값. 오류 글에서 가릴 때 키를 다시 읽지 않으려고 적어 둔다.
_SEEN: dict[str, None] = {}

Source = Literal["environment", "keychain", "file"]


class KeyStoreError(CollectError):
    """보관한 키를 읽거나 쓰지 못했을 때. 글에는 키를 담지 않는다."""


class KeyExistsError(KeyStoreError):
    """이미 키가 있어서 새로 넣지 않았을 때. 있는 키를 바꾸고 지우는 것은 사람이 터미널에서 한다."""


class KeyLockedError(KeyStoreError):
    """키는 있는데 맥이 읽게 해 주지 않을 때. 사람이 한 번 허락하면 풀린다."""


@dataclass(frozen=True)
class KeyDetails:
    """키와 함께 적어 두는 것 — 발급일, 만료일, 메모. 모르는 것은 비워 둔다."""

    issued_on: date | None = None
    expires_on: date | None = None
    memo: str = ""

    def __post_init__(self) -> None:
        """날짜의 차례와 메모의 모양을 확인한다."""
        if self.issued_on and self.expires_on and self.expires_on < self.issued_on:
            raise ValueError("만료일이 발급일보다 빠릅니다.")
        if len(self.memo) > _MAX_MEMO or not self.memo.isprintable():
            raise ValueError(f"메모는 {_MAX_MEMO}자까지, 한 줄로 적어야 합니다.")

    @property
    def days_left(self) -> int | None:
        """만료일까지 남은 날. 지났으면 음수이고, 만료일을 모르면 `None`이다."""
        return None if self.expires_on is None else (self.expires_on - date.today()).days


@dataclass(frozen=True)
class FoundKey:
    """찾은 키와 찾은 곳, 함께 적어 둔 것."""

    key: ApiKey
    source: Source
    details: KeyDetails = KeyDetails()


@dataclass(frozen=True)
class Moved:
    """파일에서 키체인으로 옮긴 결과. `left`는 키체인에 다른 키가 있어 그대로 둔 연결이다."""

    moved: list[str]
    left: list[str]


class KeyStore:
    """연결마다 키를 하나씩 보관한다. 키를 함께 쓰는 연결은 하나를 같이 넣고 지운다.

    맥에서는 로그인 키체인에 있는 항목 하나에 모든 키를 모아 둔다. 다른 곳에서는 키마다 내 계정만
    읽고 쓰는 파일이 하나 있다. 맥에서도 예전에 파일로 넣은 키는 `move_files`로 옮길 때까지
    그대로 쓴다. 키를 넣고 옮기고 지운 일은 감사 로그에 남기지만 키의 값은 남기지 않는다.
    """

    def __init__(self, folder: Path | None = None, *, audit: AuditLog | None = None) -> None:
        """키를 두는 폴더(주지 않으면 설정 폴더 아래의 `keys`)와 감사 로그를 정한다.

        키체인의 항목도 이 폴더의 경로로 나누므로, 설정 폴더가 다르면 키도 따로 둔다.
        """
        self._folder = config_dir() / "keys" if folder is None else folder
        self._files = _Files(self._folder)
        vault = open_keychain(str(self._folder.resolve()))
        self._keychain = None if vault is None else _Bundle(vault)
        self._audit = AuditLog() if audit is None else audit

    @property
    def encrypted(self) -> bool:
        """새로 넣는 키를 암호화해 두는지."""
        return self._keychain is not None

    def save(self, name: str, value: str, details: KeyDetails | None = None) -> ApiKey:
        """키를 보관한다. 이미 있으면 바꾼다. 기록을 남기지 못하면 바꾸지 않는다.

        키가 필요 없는 연결이거나 키의 모양이 틀리면 `ValueError`다. 함께 적어 둔 것도 새로 준
        것으로 바뀐다. 맥에서는 예전 파일에 있던 같은 연결의 키를 지운다.
        """
        return self._save(name, value, details, replace=True)

    def add(self, name: str, value: str, details: KeyDetails | None = None) -> ApiKey:
        """`save`와 같지만, 환경 변수나 보관한 곳에 이미 키가 있으면 `KeyExistsError`다.

        있는지 알 수 없을 때, 곧 보관한 것을 읽지 못할 때도 넣지 않고 그 오류를 낸다.
        """
        return self._save(name, value, details, replace=False)

    def _save(self, name: str, value: str, details: KeyDetails | None, *, replace: bool) -> ApiKey:
        """키를 보관한다. `replace`가 거짓이면 다른 곳에서 바꾸지 못하게 잠근 채로 있는지 본다."""
        connection = get_key_connection(name)
        kept = _Kept(read_key(name, value), details or KeyDetails())
        _check_memo(kept)
        with self._locked():
            if not replace:
                self._refuse_existing(connection)
            self._put("set", connection, kept)
            if self._keychain is not None:
                self._drop_file(connection)
        return kept.key

    def describe(self, name: str, details: KeyDetails) -> None:
        """보관한 키는 그대로 두고 함께 적어 둔 것만 바꾼다. 보관한 키가 없으면 `ValueError`다."""
        connection = get_key_connection(name)
        with self._locked():
            found = self.saved(name)
            if found is None:
                label = with_particle(connection.key_label, "을를")
                raise ValueError(f"{connection.title} {label} 보관하고 있지 않습니다.")
            kept = _Kept(found.key, details)
            _check_memo(kept)
            try:
                self._place(found.source).put(connection, kept)
            except OSError as exc:
                raise _unwritable(exc) from None

    def remove(self, name: str) -> bool:
        """보관한 키를 지운다. 지울 키가 없으면 거짓이다. 기록은 지운 뒤에 남긴다."""
        connection = get_key_connection(name)
        with self._locked():
            removed = self._keychain is not None and self._keychain.drop(connection)
            removed = self._drop_file(connection) or removed
        if removed:
            self._audit.key_change("remove", "changed", connection.name)
        return removed

    def move_files(self) -> Moved:
        """파일에 있는 키를 키체인으로 옮긴다. 키체인에서 같은 값을 읽은 뒤에 파일을 지운다.

        옮기지 못하면 오류를 내고, 그 키는 파일에 그대로 남는다. 맥이 아니면 `ValueError`다.
        """
        if self._keychain is None:
            raise ValueError("키체인은 맥에만 있습니다.")
        moved, left = [], []
        for name in self.files():
            connection = get_key_connection(name)
            with self._locked():
                kept = self._files.get(connection)
                if kept is None:
                    continue
                there = self._keychain.get(connection)
                if there is not None and there.key != kept.key:
                    left.append(name)
                    continue
                if there is None:
                    self._put("move", connection, kept)
                self._drop_file(connection)
            moved.append(name)
        return Moved(moved, left)

    def files(self) -> list[str]:
        """암호화하지 않은 파일에 키가 있는 연결의 이름."""
        return [name for name, found in CONNECTIONS.items() if self._files.has(found)]

    def allow(self) -> bool:
        """맥의 창으로 물어, 이 프로그램이 키체인의 키를 읽어도 된다는 허락을 받는다.

        이미 읽을 수 있으면 창은 뜨지 않는다. 키체인에 둔 키가 없으면 거짓이다. 허락받지
        못했거나 이번 한 번만 허락받았으면 `KeyLockedError`다.
        """
        if self._keychain is None:
            return False
        return self._keychain.allow()

    def find(self, name: str) -> FoundKey | None:
        """환경 변수, 보관한 키의 차례로 찾는다. 없으면 `None`이다. 맥의 창은 띄우지 않는다."""
        connection = get_key_connection(name)
        if connection.key_env is None:
            return None
        value = _environment(connection)
        found = FoundKey(ApiKey(value), "environment") if value else self.saved(name)
        if found is not None:
            _SEEN[found.key.secret] = None
        return found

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

    def saved(self, name: str) -> FoundKey | None:
        """환경 변수는 보지 않고, 보관한 키만 키체인, 파일의 차례로 찾는다."""
        connection = get_key_connection(name)
        locked = None
        if self._keychain is not None:
            try:
                kept = self._keychain.get(connection)
            except KeyLockedError as exc:
                # 아직 옮기지 않은 키가 파일에 있으면 수집을 멈추지 않는다.
                locked, kept = exc, None
            if kept is not None:
                return FoundKey(kept.key, "keychain", kept.details)
        kept = self._files.get(connection)
        if kept is not None:
            return FoundKey(kept.key, "file", kept.details)
        if locked is not None:
            raise locked
        return None

    def _refuse_existing(self, connection: Connection) -> None:
        """이미 키가 있으면 `KeyExistsError`를 낸다."""
        found = self.find(connection.name)
        if found is None:
            return
        label = with_particle(connection.key_label, "이가")
        if found.source == "environment":
            raise KeyExistsError(
                f"{connection.title} {label} {connection.key_env} 환경 변수에 이미 있습니다. "
                "바꾸려면 그 변수를 고치세요."
            )
        raise KeyExistsError(
            f"{connection.title} {label} 이미 있습니다. 바꾸려면 터미널에서 "
            f"automaticrest key set {connection.name} 명령을 실행하세요."
        )

    def _place(self, source: Source) -> _Place:
        """키를 둔 곳."""
        return self._keychain if source == "keychain" and self._keychain else self._files

    def _put(self, action: Literal["set", "move"], connection: Connection, kept: _Kept) -> None:
        """키를 두고 기록한다. 둘 가운데 하나라도 못 하면 앞의 상태로 되돌린다."""
        place = self._files if self._keychain is None else self._keychain
        previous = place.get(connection)
        self._audit.key_change(action, "changing", connection.name)
        try:
            place.put(connection, kept)
        except (OSError, KeyStoreError) as exc:
            self._audit.key_change(action, "failed", connection.name)
            if isinstance(exc, KeyStoreError):
                raise
            raise _unwritable(exc) from None
        try:
            self._audit.key_change(action, "changed", connection.name)
        except AuditLogError:
            with suppress(OSError, KeyStoreError):
                if previous is None:
                    place.drop(connection)
                else:
                    place.put(connection, previous)
            raise

    def _drop_file(self, connection: Connection) -> bool:
        """키 파일을 지운다. 없으면 거짓이다."""
        try:
            return self._files.drop(connection)
        except OSError as exc:
            raise KeyStoreError(f"키 파일을 지우지 못했습니다({type(exc).__name__}).") from None

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """두 프로그램이 키를 함께 바꾸지 못하게 한다. 키를 읽는 것은 막지 않는다."""
        path = self._folder.with_name(f"{self._folder.name}.lock")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600)
            lock = lock_file(path, _LOCK_TIMEOUT)
        except (OSError, sqlite3.Error) as exc:
            raise _unwritable(exc) from None
        if lock is None:
            raise KeyStoreError("다른 곳에서 키를 바꾸고 있습니다. 그쪽이 끝난 뒤에 다시 하세요.")
        with closing(lock):
            yield


def read_key(name: str, value: str) -> ApiKey:
    """입력받은 키의 앞뒤 공백을 떼고 모양을 확인한다. 보관하지 않는다.

    키가 필요 없는 연결이거나 모양이 틀리면 `ValueError`고, 그 글에 값을 담지 않는다. 뒤에 나는
    오류의 글에서도 가려지도록 `known_values`에 더한다.
    """
    _SEEN[value.strip()] = None
    return _checked(get_key_connection(name), value)


def known_values() -> list[str]:
    """이 프로그램이 지금까지 다룬 키와, 환경 변수에 있는 키의 값. 보관한 키를 새로 읽지 않는다."""
    given = [_environment(connection) for connection in CONNECTIONS.values()]
    return [value for value in dict.fromkeys([*given, *_SEEN]) if value]


@dataclass(frozen=True)
class _Kept:
    """보관하는 것 하나 — 키와 함께 적어 두는 것."""

    key: ApiKey
    details: KeyDetails


class _Place(Protocol):
    """키를 두는 곳. 연결마다 하나씩 둔다."""

    def get(self, connection: Connection) -> _Kept | None:
        """둔 키를 읽는다. 없으면 `None`이다."""
        ...

    def put(self, connection: Connection, kept: _Kept) -> None:
        """키를 둔다. 이미 있으면 바꾼다."""
        ...

    def drop(self, connection: Connection) -> bool:
        """키를 지운다. 없으면 거짓이다."""
        ...


class _Files:
    """키마다 파일 하나. 날짜와 메모가 있으면 옆에 JSON 파일을 하나 더 둔다."""

    def __init__(self, folder: Path) -> None:
        """파일을 두는 폴더를 정한다."""
        self._folder = folder

    def has(self, connection: Connection) -> bool:
        """이 연결의 키 파일이 있는지. 다른 연결의 키를 함께 쓰면 거짓이다."""
        return connection.key_env is not None and self._path(connection).is_file()

    def get(self, connection: Connection) -> _Kept | None:
        """키 파일을 읽는다."""
        try:
            value = self._path(connection).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise _unreadable(connection, type(exc).__name__) from None
        if _KEY.fullmatch(value) is None:
            raise _unreadable(connection, "모양이 다름")
        try:
            details = json.loads(self._details_path(connection).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            details = None
        return _Kept(ApiKey(value), _read_details(details))

    def put(self, connection: Connection, kept: _Kept) -> None:
        """내 계정만 쓰는 폴더에 내 계정만 읽고 쓰는 파일로 저장한다."""
        self._folder.mkdir(parents=True, exist_ok=True)
        self._folder.chmod(0o700)
        path = self._details_path(connection)
        # 도중에 멈춰도 새 키 옆에 예전 키의 날짜가 남지 않게 먼저 지운다.
        path.unlink(missing_ok=True)
        write_private(self._path(connection), f"{kept.key.secret}\n")
        if kept.details != KeyDetails():
            write_private(path, f"{json.dumps(_written_details(kept.details))}\n")

    def drop(self, connection: Connection) -> bool:
        """파일을 지운다."""
        self._details_path(connection).unlink(missing_ok=True)
        try:
            self._path(connection).unlink()
        except FileNotFoundError:
            return False
        return True

    def _path(self, connection: Connection) -> Path:
        """연결 하나의 키 파일 경로."""
        return self._folder / f"{connection.name}.key"

    def _details_path(self, connection: Connection) -> Path:
        """날짜와 메모를 두는 파일의 경로."""
        return self._folder / f"{connection.name}.json"


class _Bundle:
    """키체인의 항목 하나에 모은 모든 키. 맥이 허락을 물을 때 창이 한 번만 뜨게 한곳에 둔다."""

    def __init__(self, vault: Vault) -> None:
        """항목을 정한다."""
        self._vault = vault

    def get(self, connection: Connection) -> _Kept | None:
        """항목을 읽어 이 연결의 키를 찾는다."""
        entry = self._entries(self._read()).get(connection.name)
        if entry is None:
            return None
        if not isinstance(entry, dict) or _KEY.fullmatch(str(entry.get("key"))) is None:
            raise _unreadable(connection, "모양이 다름")
        return _Kept(ApiKey(entry["key"]), _read_details(entry))

    def put(self, connection: Connection, kept: _Kept) -> None:
        """이 연결의 키만 바꿔 항목을 다시 쓰고, 읽어서 같은지 본다."""
        entry = {"key": kept.key.secret, **_written_details(kept.details)}
        self._change(lambda entries: {**entries, connection.name: entry})

    def drop(self, connection: Connection) -> bool:
        """이 연결의 키만 빼고 다시 쓴다. 남은 키가 없으면 항목을 지운다."""
        name = connection.name
        if name not in self._entries(self._read()):
            return False
        self._change(lambda entries: {key: entries[key] for key in entries if key != name})
        return True

    def allow(self) -> bool:
        """창으로 허락을 받고, 창 없이도 읽히는지 본다."""
        if self._read(ask=True) is None:
            return False
        self._read()
        return True

    def _change(self, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """항목을 바꾼다. 쓴 것이 그대로 읽히지 않으면 되돌리고 오류를 낸다."""
        before = self._read()
        entries = change(self._entries(before))
        after = json.dumps({"version": 1, "keys": entries}).encode() if entries else None
        try:
            self._write(after)
            same = self._read() == after
        except KeyStoreError:
            self._restore(before)
            raise
        if not same:
            self._restore(before)
            raise KeyStoreError("키체인에 넣은 키가 그대로 읽히지 않아 되돌렸습니다.")

    def _restore(self, data: bytes | None) -> None:
        """바꾸기 전으로 되돌린다."""
        with suppress(KeyStoreError):
            self._write(data)

    def _write(self, data: bytes | None) -> None:
        """항목을 쓴다. `None`이면 지운다."""
        with _keychain_errors("쓰지"):
            if data is None:
                self._vault.delete()
            else:
                self._vault.write(data)

    def _read(self, *, ask: bool = False) -> bytes | None:
        """항목을 그대로 읽는다."""
        with _keychain_errors("읽지"):
            return self._vault.read(ask=ask)

    @staticmethod
    def _entries(data: bytes | None) -> dict[str, Any]:
        """항목에 든 연결 이름과 키. 모르는 이름도 다시 쓸 때 잃지 않게 그대로 둔다."""
        if data is None:
            return {}
        try:
            found = json.loads(data)
            if found["version"] == 1 and isinstance(found["keys"], dict):
                return dict(found["keys"])
        except (ValueError, LookupError, TypeError):
            pass
        raise KeyStoreError(
            "키체인의 AutomaticREST 항목이 모르는 모양이라 바꾸지 않았습니다. 더 새 버전으로 넣은 "
            "것이면 automaticrest를 새로 설치하세요. 아니면 키체인 접근 앱에서 그 항목을 지운 뒤 "
            "키를 다시 넣으세요."
        )


@contextmanager
def _keychain_errors(verb: str) -> Iterator[None]:
    """키체인의 오류를 할 일을 알려 주는 오류로 바꾼다."""
    try:
        yield
    except KeychainLockedError as exc:
        raise KeyLockedError(
            f"맥이 키체인의 키를 {verb} 못하게 했습니다({exc}). 키는 그대로 있습니다. 로그인 "
            "키체인이 잠겼거나, 파이썬이나 automaticrest를 바꾼 뒤라 다시 허락해야 합니다. "
            "터미널에서 automaticrest key allow 명령을 실행하고 창이 뜨면 '항상 허용'을 누르세요."
        ) from None
    except KeychainError as exc:
        raise KeyStoreError(f"맥의 키체인을 {verb} 못했습니다(상태 {exc}).") from None


def _environment(connection: Connection) -> str:
    """환경 변수로 준 키. 없으면 빈 글자다."""
    return "" if connection.key_env is None else (os.environ.get(connection.key_env) or "").strip()


def _written_details(details: KeyDetails) -> dict[str, str]:
    """적어 둔 것을 JSON으로 쓸 모양. 비운 것은 뺀다."""
    given = {"issued_on": details.issued_on, "expires_on": details.expires_on}
    found = {name: day.isoformat() for name, day in given.items() if day is not None}
    return {**found, "memo": details.memo} if details.memo else found


def _read_details(data: object) -> KeyDetails:
    """JSON에서 날짜와 메모를 읽는다. 없거나 읽을 수 없으면 비워 둔다. 키는 그래도 쓸 수 있다."""
    if not isinstance(data, Mapping):
        return KeyDetails()
    try:
        issued, expires = (
            None if data.get(name) is None else date.fromisoformat(str(data[name]))
            for name in ("issued_on", "expires_on")
        )
        return KeyDetails(issued, expires, str(data.get("memo", "")))
    except ValueError:
        return KeyDetails()


def _check_memo(kept: _Kept) -> None:
    """메모에 키를 적지 못하게 한다. 메모는 화면에 그대로 나온다."""
    if kept.key.secret in kept.details.memo:
        raise ValueError("메모에는 키를 적지 마세요.")


def _unwritable(exc: Exception) -> KeyStoreError:
    """키를 쓰지 못한 오류."""
    return KeyStoreError(f"키를 저장하지 못했습니다({type(exc).__name__}).")


def _unreadable(connection: Connection, reason: str) -> KeyStoreError:
    """읽지 못한 키의 오류. 다시 넣는 방법을 알려 준다."""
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
