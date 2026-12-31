"""명령의 입력과 출력 — 인자를 읽고, 결과를 글이나 JSON으로 쓴다."""

from __future__ import annotations

import argparse
import errno
import json
import re
import sys
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from typing import Any, NoReturn, TextIO

from automaticrest.collect.client import mask_secret_in_rows
from automaticrest.keys import known_values

#: 이보다 짧은 키는 다른 낱말과 겹칠 수 있어 화면의 글에서 찾아 가리지 않는다.
_MASKED_LENGTH = 8
#: 터미널이 명령으로 알아듣는 제어 문자. 줄바꿈은 뺀다.
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


class UsageError(Exception):
    """명령을 잘못 썼을 때. 글에는 받은 값을 담지 않는다."""

    def __init__(self, message: str, usage: str = "") -> None:
        """틀린 곳과 쓰는 법을 담는다."""
        self.usage = usage
        super().__init__(message)


class OutputClosedError(Exception):
    """출력을 받는 쪽이 먼저 닫아 더 쓸 수 없을 때. `head`처럼 앞부분만 읽고 끝내면 난다."""


class Parser(argparse.ArgumentParser):
    """받은 값을 오류 글에 되풀이하지 않는 명령 해석기. 옵션 이름은 줄여 쓸 수 없다."""

    def __init__(self, **options: Any) -> None:
        """옵션 이름을 줄여 쓰지 못하게 한다. 나머지는 `argparse`와 같다."""
        super().__init__(**{**options, "allow_abbrev": False})

    def error(self, message: str) -> NoReturn:
        """끝내지 않고 `UsageError`를 낸다. 어떻게 끝낼지는 부른 쪽이 정한다."""
        text = f"{_without_value(message)} 자세한 것은 {self.prog} --help"
        raise UsageError(text, self.format_usage().rstrip())

    def _print_message(self, message: str, file: Any = None) -> None:
        """도움말처럼 `argparse`가 직접 쓰는 글도 터미널이 보여 줄 수 있는 글로 내보낸다."""
        if message:
            stream: TextIO = sys.stdout if file is None else file
            _write_whole(stream, message)


def _without_value(message: str) -> str:
    """`argparse`의 오류 글을 받은 값이 없는 글로 바꾼다. 모르는 글은 옮기지 않는다."""
    where, _, reason = message.partition(": ")
    if where == "the following arguments are required":
        return f"빠진 인자가 있습니다: {reason}."
    if not where.startswith("argument "):
        return "인자가 틀렸습니다."
    name = where.removeprefix("argument ")
    if reason.startswith("invalid choice"):
        return f"{name}: 목록에 없는 값입니다."
    if reason.startswith("expected"):
        return f"{name}: 값의 수가 틀렸습니다."
    if reason.startswith("ignored explicit argument"):
        return f"{name}: 값을 받지 않는 옵션입니다."
    return f"{name}: 값이 틀렸습니다."


class Output:
    """명령 하나의 출력. JSON이면 결과 하나만 표준 출력에, 나머지는 표준 오류에 쓴다."""

    def __init__(self, as_json: bool) -> None:
        """JSON으로 쓸지 정한다. `run_id`를 정해 두면 실패한 JSON에 함께 적는다."""
        self.as_json = as_json
        self.run_id: str | None = None

    def line(self, text: str) -> None:
        """사람이 읽는 결과 한 줄. JSON이면 쓰지 않는다."""
        if not self.as_json:
            _write(sys.stdout, text)

    def guide(self, text: str) -> None:
        """사람에게 묻기 전에 보여 주는 안내."""
        _write(sys.stderr if self.as_json else sys.stdout, text)

    def note(self, text: str) -> None:
        """진행 상황과 알림."""
        _write(sys.stderr, text)

    def result(self, data: Mapping[str, object]) -> None:
        """JSON 결과. 글이면 쓰지 않는다."""
        if self.as_json:
            _write_json({"ok": True, **data})

    def declined(self, text: str) -> None:
        """사람이 하지 않기로 했을 때. JSON이면 오류로 쓴다."""
        self.line(text)
        if self.as_json:
            self.error("Declined", text)

    def error(self, name: str, message: str, retry_at: datetime | None = None) -> None:
        """실패한 이유와, 알면 다시 할 수 있는 시각(JSON). 글에 든 API 키는 가린다."""
        text = masked(message)
        if self.as_json:
            error = {"name": name, "message": text}
            if retry_at is not None:
                error["retry_at"] = retry_at.isoformat()
            run = {} if self.run_id is None else {"run_id": self.run_id}
            _write_json({"ok": False, **run, "error": error})
        else:
            _write(sys.stderr, text)


def masked(text: str) -> str:
    """이 프로그램이 다룬 API 키가 글에 들어 있으면 그 자리를 `****`로 가린다."""
    keys = [key for key in known_values() if len(key) >= _MASKED_LENGTH]
    # 긴 키부터 가려야 짧은 키가 긴 키의 앞부분을 먼저 바꿔 일부를 남기지 않는다.
    for key in sorted(keys, key=len, reverse=True):
        text = mask_secret_in_rows([{"text": text}], key)[0]["text"]
    return text


def finish_output() -> None:
    """도움말처럼 `argparse`가 쓰고 남은 글까지 표준 출력에 내보낸다."""
    try:
        sys.stdout.flush()
    except OSError as exc:
        if _is_closed_pipe(exc):
            raise OutputClosedError from None


def drop_output() -> None:
    """닫힌 출력에 남은 글을 버린다. 그대로 두면 파이썬이 끝나면서 오류 글을 낸다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except OSError:
            with suppress(OSError):
                stream.close()


def _readable(stream: TextIO, text: str) -> str:
    """터미널이 보여 줄 수 있는 글로 바꾼다. 제어 문자는 빈칸으로, 쓸 수 없는 글자는 `\\u`로."""
    encoding = stream.encoding or "utf-8"
    return _CONTROL.sub(" ", text).encode(encoding, "backslashreplace").decode(encoding)


def _write(stream: TextIO, text: str) -> None:
    """한 줄을 쓴다. 제어 문자는 빈칸으로, 쓸 수 없는 글자는 `\\u` 표기로 바꾼다."""
    _print(_readable(stream, text), stream)


def _write_whole(stream: TextIO, text: str) -> None:
    """여러 줄을 받은 그대로 내보낸다. 받는 쪽이 이미 닫았으면 `OutputClosedError`를 낸다."""
    try:
        stream.write(_readable(stream, text))
        stream.flush()
    except OSError as exc:
        if _is_closed_pipe(exc):
            raise OutputClosedError from None
        raise


def _write_json(data: Mapping[str, object]) -> None:
    """JSON 하나를 표준 출력에 쓴다. 출력이 UTF-8이 아니면 ASCII로만 쓴다."""
    utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
    _print(json.dumps(data, ensure_ascii=not utf8), sys.stdout)


def _print(text: str, stream: TextIO) -> None:
    """한 줄을 바로 내보낸다. 받는 쪽이 이미 닫았으면 `OutputClosedError`를 낸다."""
    try:
        print(text, file=stream, flush=True)
    except OSError as exc:
        if _is_closed_pipe(exc):
            raise OutputClosedError from None
        raise


def _is_closed_pipe(exc: OSError) -> bool:
    """받는 쪽이 닫아서 난 오류인지 본다. Windows는 `EINVAL`로 알릴 때도 있다."""
    return isinstance(exc, BrokenPipeError) or (
        sys.platform == "win32" and exc.errno == errno.EINVAL
    )
