"""맥의 키체인 — 운영체제가 암호화해 두는 항목 하나를 읽고, 쓰고, 지운다."""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import cache
from typing import Any, Protocol

#: 항목의 서비스 이름. 키체인 접근 앱에도 이 이름으로 보인다.
SERVICE = "AutomaticREST"

_FRAMEWORKS = "/System/Library/Frameworks"
_UTF8 = 0x08000100
_OK = 0
_NOT_FOUND = -25300
_DUPLICATE = -25299
#: 사람이 창에서 허락하거나 키체인을 열어야 하는 상태들. 창을 띄우지 못하게 하면 이 값이 온다.
_NEEDS_PERSON = frozenset(
    {
        -25308,  # errSecInteractionNotAllowed
        -25315,  # errSecInteractionRequired
        -25293,  # errSecAuthFailed
        -128,  # errSecUserCanceled
    }
)
#: 항목을 가리키거나 바꿀 때 주는 값. 정수는 이미 만들어진 객체의 주소다.
_Value = str | bytes | int | None
#: 창을 막는 설정은 프로그램 전체에 하나라서, 한 번에 한 스레드만 바꾼다.
_LOCK = threading.RLock()


class KeychainError(Exception):
    """키체인을 쓰지 못했을 때. 글에는 상태 번호만 담는다."""


class KeychainLockedError(KeychainError):
    """사람이 허락하거나 키체인을 열어야 해서 쓰지 못했을 때."""


class Vault(Protocol):
    """바이트 하나를 암호화해 두는 자리."""

    def read(self, *, ask: bool = False) -> bytes | None:
        """둔 값을 읽는다. 없으면 `None`이다."""
        ...

    def write(self, data: bytes) -> None:
        """값을 둔다. 이미 있으면 바꾼다."""
        ...

    def delete(self) -> None:
        """값을 지운다. 없으면 그대로 둔다."""
        ...


class Keychain:
    """로그인 키체인에 있는 항목 하나.

    맥의 확인 창은 `read(ask=True)`만 띄운다. 나머지는 창이 필요하면 기다리지 않고
    `KeychainLockedError`를 낸다.
    """

    def __init__(self, account: str, *, service: str = SERVICE) -> None:
        """항목을 가리키는 계정 이름과 서비스 이름을 정한다."""
        self._names: dict[str, _Value] = {"kSecAttrService": service, "kSecAttrAccount": account}

    def read(self, *, ask: bool = False) -> bytes | None:
        """둔 값을 읽는다. 없으면 `None`이다. `ask`가 참이면 맥이 창으로 물을 수 있다."""
        cf, sec = _frameworks()
        found = ctypes.c_void_p()
        wanted = {**self._names, "kSecReturnData": _constant(cf, "kCFBooleanTrue")}
        with _windows(ask), _query(wanted) as query:
            status = sec.SecItemCopyMatching(query, ctypes.byref(found))
        if status == _NOT_FOUND:
            return None
        _check(status)
        try:
            return ctypes.string_at(cf.CFDataGetBytePtr(found), cf.CFDataGetLength(found))
        finally:
            cf.CFRelease(found)

    def write(self, data: bytes) -> None:
        """값을 둔다. 이미 있으면 읽어도 되는 프로그램의 목록은 그대로 두고 값만 바꾼다."""
        _cf, sec = _frameworks()
        with _windows(False), _query(self._names) as query:
            with _dictionary({"kSecValueData": data}) as change:
                status = sec.SecItemUpdate(query, change)
            if status == _NOT_FOUND:
                label = f"{SERVICE} API 키"
                with _query({**self._names, "kSecAttrLabel": label, "kSecValueData": data}) as item:
                    status = sec.SecItemAdd(item, None)
        _check(status)

    def delete(self) -> None:
        """값을 지운다. 없으면 그대로 둔다."""
        _cf, sec = _frameworks()
        with _windows(False), _query(self._names) as query:
            status = sec.SecItemDelete(query)
        if status != _NOT_FOUND:
            _check(status)


def open_keychain(account: str) -> Vault | None:
    """이 컴퓨터의 키체인에 있는 항목. 맥이 아니면 `None`이다."""
    return Keychain(account) if sys.platform == "darwin" else None


def _check(status: int) -> None:
    """성공이 아닌 상태를 오류로 바꾼다."""
    if status == _OK:
        return
    if status in _NEEDS_PERSON:
        raise KeychainLockedError(str(status))
    raise KeychainError(str(status))


@cache
def _frameworks() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    """CoreFoundation과 Security를 불러와 함수의 모양을 정한다."""
    cf = ctypes.CDLL(f"{_FRAMEWORKS}/CoreFoundation.framework/CoreFoundation")
    sec = ctypes.CDLL(f"{_FRAMEWORKS}/Security.framework/Security")
    pointer: Any = ctypes.c_void_p
    index: Any = ctypes.c_long
    for name, result, arguments in (
        ("CFStringCreateWithCString", pointer, [pointer, ctypes.c_char_p, ctypes.c_uint32]),
        ("CFDataCreate", pointer, [pointer, ctypes.c_char_p, index]),
        ("CFDataGetBytePtr", pointer, [pointer]),
        ("CFDataGetLength", index, [pointer]),
        ("CFDictionaryCreate", pointer, [pointer] * 3 + [index] + [pointer] * 2),
        ("CFRelease", None, [pointer]),
    ):
        function = getattr(cf, name)
        function.restype, function.argtypes = result, arguments
    for name, arguments in (
        ("SecItemCopyMatching", [pointer, pointer]),
        ("SecItemAdd", [pointer, pointer]),
        ("SecItemUpdate", [pointer, pointer]),
        ("SecItemDelete", [pointer]),
        ("SecKeychainGetUserInteractionAllowed", [pointer]),
        ("SecKeychainSetUserInteractionAllowed", [ctypes.c_ubyte]),
    ):
        function = getattr(sec, name)
        function.restype, function.argtypes = ctypes.c_int32, arguments
    return cf, sec


def _constant(library: ctypes.CDLL, name: str) -> int | None:
    """프레임워크가 내놓은 상수 객체의 주소."""
    return ctypes.c_void_p.in_dll(library, name).value


@contextmanager
def _windows(allowed: bool) -> Iterator[None]:
    """이 블록에서 맥이 확인 창을 띄워도 되는지 정하고, 끝나면 되돌린다."""
    _cf, sec = _frameworks()
    with _LOCK:
        before = ctypes.c_ubyte(1)
        _check(sec.SecKeychainGetUserInteractionAllowed(ctypes.byref(before)))
        _check(sec.SecKeychainSetUserInteractionAllowed(int(allowed)))
        try:
            yield
        finally:
            sec.SecKeychainSetUserInteractionAllowed(before.value)


@contextmanager
def _query(attributes: Mapping[str, _Value]) -> Iterator[int]:
    """일반 암호 항목 하나를 가리키는 `CFDictionary`."""
    _cf, sec = _frameworks()
    kind = _constant(sec, "kSecClassGenericPassword")
    with _dictionary({"kSecClass": kind, **attributes}) as query:
        yield query


@contextmanager
def _dictionary(attributes: Mapping[str, _Value]) -> Iterator[int]:
    """이름과 값을 `CFDictionary`로 만들고, 블록이 끝나면 놓아 준다."""
    cf, sec = _frameworks()
    made: list[int | None] = []
    values: list[int | None] = []
    try:
        for value in attributes.values():
            if isinstance(value, str):
                made.append(cf.CFStringCreateWithCString(None, value.encode("utf-8"), _UTF8))
            elif isinstance(value, bytes):
                made.append(cf.CFDataCreate(None, value, len(value)))
            values.append(made[-1] if isinstance(value, (str, bytes)) else value)
        array = ctypes.c_void_p * len(values)
        dictionary = cf.CFDictionaryCreate(
            None,
            array(*(_constant(sec, name) for name in attributes)),
            array(*values),
            len(values),
            ctypes.byref(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
            ctypes.byref(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks")),
        )
        made.append(dictionary)
        yield dictionary
    finally:
        for item in made:
            if item is not None:
                cf.CFRelease(item)
