"""`automaticrest` 명령 — 키와 연결과 한도를 정하고, 데이터를 모으고, 결과와 기록을 본다."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
import traceback
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import date, datetime
from functools import cache
from pathlib import Path
from types import TracebackType
from typing import Any

from automaticrest.audit import AuditLog, AuditLogError, AuditRecord
from automaticrest.catalog import CATALOG, Collection, Condition
from automaticrest.collect.client import (
    ApiError,
    ApiLimitExceeded,
    CollectError,
    MissingApiKeyError,
)
from automaticrest.connections import (
    CONNECTIONS,
    DATABASE,
    Connection,
    ConnectionStore,
    get_connection,
    get_key_connection,
    with_particle,
)
from automaticrest.console import (
    Output,
    OutputClosedError,
    Parser,
    UsageError,
    drop_output,
    finish_output,
    masked,
)
from automaticrest.keys import FoundKey, KeyDetails, KeyStore, KeyStoreError
from automaticrest.limits import MAX_LIMIT, UNITS, LimitStore, RequestLimitReached
from automaticrest.load import (
    PENDING,
    WAITING,
    Answer,
    DataStore,
    Loaded,
    RunInUseError,
    RunRecord,
)
from automaticrest.outbound import ConnectionDisabledError
from automaticrest.runner import Progress, ResumeError, collect, resume
from automaticrest.sending import (
    ANSWERED,
    CONFLICT,
    DONE,
    PROBLEMS,
    TOO_LARGE,
    PieceSender,
    Sent,
    StandingSending,
)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_DISABLED = 3
EXIT_NO_KEY = 4
EXIT_LIMIT = 5
EXIT_INTERRUPTED = 130
EXIT_OUTPUT_CLOSED = 141
_YES = frozenset({"y", "yes"})
#: 감사 로그의 `action`과 `result`를 화면에 보여 주는 말.
_AUDIT_LABELS = {
    ("request", "sending"): "요청 보냄",
    ("request", "received"): "응답 받음",
    ("request", "failed"): "요청 실패",
    ("request", "blocked"): "요청 막음(꺼진 연결)",
    ("connection.enable", "changing"): "연결 켜기 시작",
    ("connection.enable", "changed"): "연결 켬",
    ("connection.enable", "failed"): "연결 켜기 실패",
    ("connection.disable", "changed"): "연결 끔",
    ("key.set", "changing"): "키 넣기 시작",
    ("key.set", "changed"): "키 넣음",
    ("key.set", "failed"): "키 넣기 실패",
    ("key.move", "changing"): "키 옮기기 시작",
    ("key.move", "changed"): "키를 키체인으로 옮김",
    ("key.move", "failed"): "키 옮기기 실패",
    ("key.remove", "changed"): "키 지움",
    ("audit.read", "done"): "감사 로그 봄",
    ("audit.mark", "missing"): "마지막 표시 없음",
    ("audit.mark", "mismatch"): "마지막 표시와 다름",
}

#: 키 파일을 지우기 전에 알리는 말.
_OLD_READERS = (
    "예전 버전의 automaticrest는 키체인을 읽지 못합니다. 같은 키로 돌고 있는 예전 버전의 수집이 "
    "있으면, 그쪽을 먼저 새 버전으로 바꾸세요."
)

#: 서버가 넣지 않은 조각의 까닭을 화면에 보여 주는 말.
_PROBLEM_LABELS = {CONFLICT: "번호가 같은데 내용이 다름", TOO_LARGE: "너무 큼"}
#: 서버에서 확인을 기다리는 데이터셋이 있을 때 할 일.
_SEND_LATER = (
    "데이터베이스 화면에서 확인한 뒤 automaticrest db send로 보내세요. automaticrest db watch를 "
    "켜 두면 저절로 이어서 갑니다."
)

#: 만료일이 이만큼 남았을 때부터 알리고, 더 가까우면 바로 늘리라고 알린다.
_EXPIRY_NOTICE_DAYS = 30
_EXPIRY_URGENT_DAYS = 7

_Command = Callable[[argparse.Namespace, Output, AuditLog], int]


class CommandError(Exception):
    """명령을 마치지 못한 이유. `name`은 JSON 결과의 오류 이름이다."""

    def __init__(self, name: str, message: str) -> None:
        """오류 이름과 글을 담는다."""
        self.name = name
        super().__init__(message)


def main(argv: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. 명령을 잘못 쓰면 `SystemExit(2)`를 낸다.

    출력을 받는 쪽이 먼저 닫으면 오류 글 없이 멈춘다.
    """
    try:
        try:
            return _run(sys.argv[1:] if argv is None else list(argv))
        finally:
            finish_output()
    except OutputClosedError:
        drop_output()
        return EXIT_OUTPUT_CLOSED


def _run(given: list[str]) -> int:
    """명령을 실행한다. 오류는 글이나 JSON으로 알리고 종료 코드로 바꾼다."""
    try:
        args = _parse(given)
    except UsageError as exc:
        out = Output("--json" in given)
        if exc.usage:
            out.note(exc.usage)
        out.error("UsageError", str(exc))
        raise SystemExit(EXIT_USAGE) from None
    out = Output(args.json)
    run: _Command = args.run
    try:
        return run(args, out, AuditLog(via="command"))
    except OutputClosedError:
        raise
    except KeyboardInterrupt:
        out.error("Interrupted", "멈췄습니다.")
        return EXIT_INTERRUPTED
    except CommandError as exc:
        out.error(exc.name, str(exc))
        return EXIT_FAILED
    except CollectError as exc:
        out.error(type(exc).__name__, str(exc), exc.retry_at)
        return _exit_code(exc)
    except (OSError, ValueError) as exc:
        out.error(type(exc).__name__, str(exc))
        return _exit_code(exc)
    except Exception as exc:
        out.note(masked(traceback.format_exc()))
        out.error(type(exc).__name__, f"예상하지 못한 오류로 멈췄습니다({type(exc).__name__}).")
        return EXIT_FAILED


def _exit_code(exc: Exception) -> int:
    """오류의 종류로 종료 코드를 정한다. `ValueError`는 명령에 준 값이 틀린 것이다."""
    codes: tuple[tuple[type[Exception], int], ...] = (
        (ConnectionDisabledError, EXIT_DISABLED),
        (MissingApiKeyError, EXIT_NO_KEY),
        (ApiLimitExceeded, EXIT_LIMIT),
        (RequestLimitReached, EXIT_LIMIT),
        (ValueError, EXIT_USAGE),
    )
    return next((code for kind, code in codes if isinstance(exc, kind)), EXIT_FAILED)


# 명령의 인자


def _parse(argv: list[str]) -> argparse.Namespace:
    """인자를 읽는다. 모르는 인자는 되풀이하지 않고 `UsageError`를 낸다."""
    args, unknown = _parser().parse_known_args(argv)
    if unknown:
        text = "받지 않는 인자가 있습니다."
        if args.command == "key":
            text += " API 키는 인자로 받지 않습니다. 명령을 실행하면 물어봅니다."
        raise UsageError(text, args.usage)
    return args


@cache
def _parser() -> Parser:
    """명령의 인자를 정한다. 데이터셋이 많아 한 번만 만든다."""
    parser = Parser(prog="automaticrest", description="외부 API에서 데이터를 가져와 저장하는 도구")
    commands = parser.add_subparsers(dest="command", required=True, metavar="명령")

    actions = _group(commands, "connection", "연결을 보고, 켜고, 끈다")
    _leaf(actions, "list", "연결과 켜짐 상태를 본다", _connection_list)
    _add_connection(_leaf(actions, "enable", "연결을 켠다", _connection_enable))
    _add_connection(_leaf(actions, "disable", "연결을 끈다", _connection_disable))

    actions = _group(commands, "key", "API 키를 넣고, 보고, 지운다")
    change = _leaf(actions, "set", "키를 물어보고 이 PC에 보관한다", _key_set)
    _add_connection(change)
    _add_details(change)
    status = _leaf(actions, "status", "연결마다 키가 있는지 본다", _key_status)
    status.add_argument(
        "name", nargs="?", type=_connection_name, metavar="이름", help="연결 이름. 없으면 모두"
    )
    change = _leaf(actions, "note", "보관한 키의 발급일, 만료일, 메모를 적는다", _key_note)
    _add_connection(change)
    _add_details(change)
    _add_connection(_leaf(actions, "remove", "보관한 키를 지운다", _key_remove))
    _leaf(actions, "move", "파일에 있는 키를 맥의 키체인으로 옮긴다", _key_move)
    _leaf(actions, "allow", "맥의 키체인에 있는 키를 읽어도 된다고 허락한다", _key_allow)

    actions = _group(commands, "limit", "요청 한도를 보고 고친다")
    _leaf(actions, "show", "연결마다 요청 한도를 본다", _limit_show)
    change = _leaf(actions, "set", "내 키의 요청 한도에 맞게 고친다", _limit_set)
    _add_connection(change)
    for unit, (title, _) in UNITS.items():
        change.add_argument(
            f"--{unit}",
            type=_limit_value,
            default=argparse.SUPPRESS,
            metavar="수",
            help=f"{title}에 보낼 수 있는 요청의 수. none이면 세지 않는다",
        )
    _add_connection(_leaf(actions, "reset", "요청 한도를 처음 값으로 되돌린다", _limit_reset))

    actions = _group(commands, "dataset", "모을 수 있는 데이터를 본다")
    listing = _leaf(actions, "list", "데이터셋의 목록을 본다", _dataset_list)
    listing.add_argument(
        "--connection", type=_connection_name, metavar="이름", help="이 연결의 데이터셋만 본다"
    )
    _add_dataset(_leaf(actions, "describe", "데이터셋의 조건을 본다", _dataset_describe))

    datasets = commands.add_parser("collect", help="데이터를 모아 저장한다").add_subparsers(
        dest="dataset", required=True, metavar="데이터셋"
    )
    for name, found in CATALOG.items():
        _add_conditions(_leaf(datasets, name, found.title, _collect), found.conditions)

    actions = _group(commands, "run", "수집한 기록을 보고, 끊긴 수집을 이어받는다")
    _add_limit(_leaf(actions, "show", "마지막 수집을 본다", _run_show), 20, "볼 수집의 수")
    _leaf(actions, "resume", "끊긴 수집의 남은 조각을 받는다", _run_resume).add_argument(
        "run_id",
        nargs="?",
        metavar="번호",
        help="수집 번호. 없으면 끝나지 않고 멈춘 수집 가운데 마지막 것",
    )

    actions = _group(commands, "data", "저장한 데이터를 보고 내보낸다")
    show = _leaf(actions, "show", "저장한 행을 본다", _data_show)
    _add_dataset(show)
    _add_limit(show, 5, "볼 행의 수")
    changes = _leaf(actions, "changes", "수집이 바꾼 행을 본다", _data_changes)
    _add_dataset(changes)
    changes.add_argument(
        "--run", dest="run_id", metavar="번호", help="수집 번호. 없으면 마지막 수집"
    )
    _add_limit(changes, 20, "볼 행의 수")
    export = _leaf(actions, "export", "CSV 파일로 내보낸다", _data_export)
    _add_dataset(export)
    export.add_argument("path", type=Path, metavar="경로", help="만들 CSV 파일")
    export.add_argument("--overwrite", action="store_true", help="이미 있는 파일을 바꾼다")

    actions = _group(commands, DATABASE, "모은 데이터를 데이터베이스 서버로 보낸다")
    _leaf(actions, "status", "주소와 토큰, 보낼 조각과 보낸 조각의 수를 본다", _db_status)
    _leaf(actions, "address", "서버의 주소를 보거나 바꾼다", _db_address).add_argument(
        "address",
        nargs="?",
        metavar="주소",
        help="예: http://localhost:8710. 없으면 지금 주소를 본다",
    )
    send = _leaf(actions, "send", "아직 보내지 않은 조각을 모두 보낸다", _db_send)
    send.add_argument(
        "datasets",
        nargs="*",
        type=_dataset_name,
        metavar="데이터셋",
        help="보낼 데이터셋. 없으면 모두",
    )
    send.add_argument(
        "--from-start", action="store_true", help="이미 보낸 조각도 처음부터 다시 보낸다"
    )
    _leaf(actions, "watch", "켜 둔 동안 새로 모은 조각과 확인된 데이터를 저절로 보낸다", _db_watch)

    actions = _group(commands, "audit", "감사 로그를 보고 검사한다")
    _add_limit(_leaf(actions, "show", "마지막 기록을 본다", _audit_show), 20, "볼 기록의 수")
    _leaf(actions, "verify", "기록이 빠지거나 바뀌지 않았는지 검사한다", _audit_verify)
    return parser


def _group(commands: Any, name: str, text: str) -> Any:
    """동작을 여러 개 가진 명령을 더한다."""
    return commands.add_parser(name, help=text).add_subparsers(
        dest="action", required=True, metavar="동작"
    )


def _leaf(actions: Any, name: str, text: str, run: _Command) -> Parser:
    """실행할 함수가 있는 동작을 더한다. 모두 `--json`을 받는다."""
    parser: Parser = actions.add_parser(name, help=text, description=text)
    parser.add_argument("--json", action="store_true", help="결과를 JSON으로 쓴다")
    parser.set_defaults(run=run, usage=f"쓰는 법은 {parser.prog} --help")
    return parser


def _add_connection(parser: Parser) -> None:
    """연결 이름을 받는다."""
    parser.add_argument("name", type=_connection_name, metavar="이름", help="연결 이름")


def _add_details(parser: Parser) -> None:
    """키와 함께 적어 둘 날짜와 메모를 받는다."""
    for option, name, text in (
        ("--issued", "issued_on", "키를 받은 날. 예: 2026-12-31. none이면 지운다"),
        ("--expires", "expires_on", "키가 만료되는 날. 예: 2028-12-31. none이면 지운다"),
    ):
        parser.add_argument(
            option,
            dest=name,
            type=_date_value,
            default=argparse.SUPPRESS,
            metavar="날짜",
            help=text,
        )
    parser.add_argument(
        "--memo",
        default=argparse.SUPPRESS,
        metavar="글",
        help="키와 함께 볼 메모. 키는 적지 않는다",
    )


def _add_dataset(parser: Parser) -> None:
    """데이터셋 이름을 받는다."""
    parser.add_argument("dataset", type=_dataset_name, metavar="데이터셋", help="데이터셋 이름")


def _add_limit(parser: Parser, default: int, text: str) -> None:
    """몇 개를 볼지 받는다."""
    parser.add_argument(
        "--limit",
        type=_positive_int,
        default=default,
        metavar="개수",
        help=f"{text}(기본 {default})",
    )


def _add_conditions(parser: Parser, conditions: Sequence[Condition]) -> None:
    """데이터셋의 조건을 옵션으로 받는다. 값은 `Collection.plan`이 확인한다."""
    for condition in conditions:
        need = "꼭 필요. " if condition.required else ""
        text = f"{need}{condition.text}. 예: {condition.example_text}".replace("%", "%%")
        parser.add_argument(
            condition.option,
            dest=f"condition_{condition.name}",
            nargs="+" if condition.many else None,
            metavar="값",
            help=text,
        )


def _connection_name(text: str) -> str:
    """목록에 있는 연결 이름만 받는 명령 인자."""
    if text not in CONNECTIONS:
        raise UsageError(f"연결 이름은 {', '.join(CONNECTIONS)} 중 하나여야 합니다.")
    return text


def _dataset_name(text: str) -> str:
    """목록에 있는 데이터셋 이름만 받는 명령 인자."""
    if text not in CATALOG:
        raise UsageError(
            "목록에 없는 데이터셋입니다. automaticrest dataset list 명령으로 볼 수 있습니다."
        )
    return text


def _limit_value(text: str) -> int | None:
    """요청 한도나 `none`을 받는 명령 인자."""
    if text == "none":
        return None
    if not (text.isascii() and text.isdigit() and len(text) <= 10 and 0 < int(text) <= MAX_LIMIT):
        raise UsageError(f"요청 한도는 1부터 {MAX_LIMIT:,}까지의 정수나 none이어야 합니다.")
    return int(text)


def _date_value(text: str) -> date | None:
    """날짜나 `none`을 받는 명령 인자."""
    if text == "none":
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise UsageError("날짜는 2026-12-31 모양이나 none이어야 합니다.") from None


def _positive_int(text: str) -> int:
    """1 이상의 정수만 받는 명령 인자."""
    if not (text.isascii() and text.isdigit() and len(text) <= 9 and int(text) > 0):
        raise UsageError("--limit은 1 이상의 정수여야 합니다.")
    return int(text)


# connection


def _connection_list(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """연결마다 켜짐 여부, 이름, 호스트, 서비스를 한 줄에 적는다."""
    store = ConnectionStore(audit=audit)
    found = []
    for connection in CONNECTIONS.values():
        enabled = store.is_enabled(connection.name)
        state = "켜짐" if enabled else "꺼짐"
        host = store.host(connection.name)
        out.line(f"{state}  {connection.name:<12}  {host:<22}  {connection.title}")
        found.append(
            {
                "name": connection.name,
                "title": connection.title,
                "host": host,
                "enabled": enabled,
            }
        )
    out.result({"connections": found})
    return EXIT_OK


def _connection_enable(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """터미널에서 사람에게 확인을 받은 뒤 연결을 켠다."""
    store = ConnectionStore(audit=audit)
    connection = get_connection(args.name)
    result = {"connection": connection.name, "enabled": True}
    if store.is_enabled(connection.name):
        out.line(f"{connection.title} 연결은 이미 켜져 있습니다.")
        out.result(result)
        return EXIT_OK
    _need_terminal("연결을 켜는 일은 터미널에서 직접 확인해야 합니다.")
    if connection.address is None:
        out.guide(f"{connection.title} 연결을 켜면 {connection.host}에 요청을 보낼 수 있습니다.")
    else:
        address = store.address(connection.name)
        out.guide(
            f"{connection.title} 연결을 켜면 모은 데이터를 {address}로 보냅니다. "
            "켠 뒤에 모으는 것은 이어서 가고, 그 데이터셋에서 전에 모은 것도 함께 갑니다."
        )
    if not _confirmed(out, "켤까요? [y/N] "):
        out.declined("켜지 않았습니다.")
        return EXIT_FAILED
    try:
        store.enable(connection.name)
    except OSError as exc:
        raise _state_error(exc) from None
    out.line(f"{connection.title} 연결을 켰습니다.")
    out.result(result)
    return EXIT_OK


def _connection_disable(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """연결을 끈다. 확인을 받지 않는다."""
    connection = get_connection(args.name)
    try:
        ConnectionStore(audit=audit).disable(connection.name)
    except AuditLogError as exc:
        raise CommandError(
            type(exc).__name__, f"{connection.title} 연결은 껐습니다. {exc}"
        ) from None
    except OSError as exc:
        raise _state_error(exc) from None
    out.line(f"{connection.title} 연결을 껐습니다.")
    out.result({"connection": connection.name, "enabled": False})
    return EXIT_OK


def _state_error(exc: OSError) -> CommandError:
    """켜고 끈 상태를 쓰지 못한 오류."""
    return CommandError(type(exc).__name__, f"연결 상태를 저장하지 못했습니다: {exc}")


def _need_terminal(message: str) -> None:
    """사람이 터미널에서 실행한 것이 아니면 멈춘다."""
    if sys.stdin is None or not sys.stdin.isatty():
        raise CommandError("TerminalRequired", message)


def _confirmed(out: Output, question: str) -> bool:
    """터미널에서 예, 아니요를 묻는다. 그냥 넘기면 아니요다."""
    if out.as_json:
        out.guide(question)
        question = ""
    try:
        answer = input(question)
    except EOFError:
        answer = ""
    return answer.strip().lower() in _YES


# key


def _key_set(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """터미널에서 키를 물어보고 보관한다. 입력하는 키는 화면에 나오지 않는다."""
    connection = get_key_connection(args.name)
    if connection.key_env is None:
        raise ValueError(f"{connection.title} 연결에는 API 키가 필요 없습니다.")
    _need_terminal(
        f"{with_particle(connection.key_label, '은는')} 터미널에서 직접 넣어야 합니다. "
        f"{connection.key_env} 환경 변수로도 줄 수 있습니다."
    )
    details = _details(args, KeyDetails())
    store = KeyStore(audit=audit)
    if connection.signup_url is not None:
        out.guide(f"받는 곳: {connection.signup_url}")
    if connection.signup_note:
        out.guide(f"받는 방법: {connection.signup_note}")
    if connection.terms:
        out.guide(f"이용 조건: {connection.terms}")
    if store.encrypted and connection.name in store.files():
        out.guide(f"새로 넣으면 암호화하지 않은 예전 키 파일을 지웁니다. {_OLD_READERS}")
    value = _ask_key(
        f"{connection.title} {connection.key_label}(입력해도 화면에 보이지 않습니다): "
    )
    if not value.strip():
        out.declined(f"{with_particle(connection.key_label, '을를')} 넣지 않았습니다.")
        return EXIT_FAILED
    shown = connection.masked(store.save(connection.name, value, details))
    label = with_particle(connection.key_label, "을를")
    out.line(f"{connection.title} {label} 보관했습니다: {shown}")
    if details.expires_on is None and connection.key_life:
        out.note(
            f"만료일을 적어 두면 가까워질 때 알려 드립니다. {connection.key_life} "
            f"적는 법: automaticrest key note {connection.name} --expires 2028-12-31"
        )
    _note_environment(connection, store, out)
    out.result({"connection": connection.name, "masked": shown})
    return EXIT_OK


def _details(args: argparse.Namespace, before: KeyDetails) -> KeyDetails:
    """명령에 준 날짜와 메모만 바꾼다."""
    names = ("issued_on", "expires_on", "memo")
    return replace(before, **{name: value for name, value in vars(args).items() if name in names})


def _key_note(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """보관한 키의 날짜와 메모를 고친다. 키는 다시 묻지 않는다."""
    connection = get_key_connection(args.name)
    store = KeyStore(audit=audit)
    details = _details(args, KeyDetails())
    if details == KeyDetails() and not {"issued_on", "expires_on", "memo"} & set(vars(args)):
        raise ValueError("적을 것을 주세요: --issued, --expires, --memo")
    found = store.saved(connection.name)
    if found is not None:
        details = _details(args, found.details)
    store.describe(connection.name, details)
    out.line(f"{connection.name:<12}  {_details_text(details) or '적어 둔 것이 없습니다.'}")
    out.result({"connection": connection.name, **_details_result(details)})
    return EXIT_OK


def _ask_key(prompt: str) -> str:
    """화면에 보이지 않게 키를 입력받는다. 가릴 수 없는 터미널이면 받지 않는다."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise CommandError(
                "TerminalRequired", "입력을 가릴 수 없는 터미널이라 키를 받지 않았습니다."
            ) from None
        except EOFError:
            return ""


def _note_environment(connection: Connection, store: KeyStore, out: Output) -> None:
    """환경 변수의 키를 먼저 쓴다는 것을 알린다."""
    found = store.find(connection.name)
    if found is not None and found.source == "environment":
        out.note(f"{connection.key_env} 환경 변수가 있어서 그 값을 먼저 씁니다.")


def _key_status(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """연결마다 요청 주소와 키의 상태를 적는다. 읽지 못한 키가 있으면 실패로 끝난다."""
    store = KeyStore(audit=audit)
    connections = ConnectionStore(audit=audit)
    names = list(CONNECTIONS) if args.name is None else [args.name]
    found, failures, notices = [], [], []
    for name in names:
        connection = get_connection(name)
        try:
            key = store.find(name)
        except KeyStoreError as exc:
            failures.append(str(exc))
            continue
        address = connections.address(name)
        out.line(f"{name:<12}  {address:<38}  {_key_state(connection, key)}")
        notice = None if key is None else _expiry_notice(connection, key.details)
        if notice is not None and connection.key_from is None:
            notices.append(notice)
        found.append(
            {
                "connection": name,
                "address": address,
                "required": connection.key_env is not None,
                "environment_variable": connection.key_env,
                "source": None if key is None else key.source,
                "encrypted": None if key is None else key.source == "keychain",
                "masked": None if key is None else connection.masked(key.key),
                **_details_result(KeyDetails() if key is None else key.details),
            }
        )
    for notice in notices:
        out.note(notice)
    if store.encrypted and store.files():
        out.note(
            "암호화하지 않은 파일에 키가 있습니다. automaticrest key move 명령으로 맥의 키체인에 "
            "옮기세요."
        )
    if failures:
        raise CommandError(KeyStoreError.__name__, "\n".join(dict.fromkeys(failures)))
    out.result({"keys": found})
    return EXIT_OK


def _key_state(connection: Connection, found: FoundKey | None) -> str:
    """키의 상태를 사람이 읽는 말로 바꾼다."""
    if connection.key_env is None:
        return "필요 없음"
    if found is None:
        return "없음"
    places = {
        "environment": f"환경 변수 {connection.key_env}(암호화하지 않음)",
        "keychain": "맥의 키체인",
        "file": "파일(암호화하지 않음)",
    }
    parts = [connection.masked(found.key), places[found.source], _details_text(found.details)]
    return "  ".join(part for part in parts if part)


def _details_text(details: KeyDetails) -> str:
    """날짜와 메모를 사람이 읽는 말로 적는다."""
    parts = []
    if details.issued_on is not None:
        parts.append(f"발급 {details.issued_on}")
    if details.expires_on is not None and details.days_left is not None:
        left = details.days_left
        parts.append(
            f"만료 {details.expires_on}({f'{left:,}일 남음' if left >= 0 else f'{-left:,}일 지남'})"
        )
    if details.memo:
        parts.append(f"메모: {details.memo}")
    return ", ".join(parts)


def _details_result(details: KeyDetails) -> dict[str, object]:
    """날짜와 메모를 JSON으로 알려 줄 모양."""
    return {
        "issued_on": None if details.issued_on is None else details.issued_on.isoformat(),
        "expires_on": None if details.expires_on is None else details.expires_on.isoformat(),
        "days_left": details.days_left,
        "memo": details.memo,
    }


def _expiry_notice(connection: Connection, details: KeyDetails) -> str | None:
    """만료일이 가깝거나 지났을 때의 알림. 아직 멀었거나 만료일을 모르면 `None`이다."""
    left = details.days_left
    if left is None or left > _EXPIRY_NOTICE_DAYS:
        return None
    label = f"{connection.title} {connection.key_label}"
    change = f"automaticrest key note {connection.name} --expires 날짜 명령으로 고치세요."
    if left < 0:
        return f"{label}의 만료일({details.expires_on})이 지났습니다. 이미 늘렸으면 {change}"
    text = f"{label}의 만료일이 {left}일 남았습니다({details.expires_on})."
    if left <= _EXPIRY_URGENT_DAYS:
        text += f" 지금 사이트에서 늘리거나 새로 받으세요. 이미 늘렸으면 {change}"
    return text


def _note_expiry(name: str, keys: KeyStore, out: Output) -> None:
    """모으기 전에 이 연결의 키가 곧 만료되는지 알린다. 지났어도 수집은 막지 않는다."""
    connection = get_key_connection(name)
    found = keys.find(name)
    notice = None if found is None else _expiry_notice(connection, found.details)
    if notice is not None:
        out.note(notice)


def _key_move(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """사람에게 확인을 받고 파일에 있는 키를 키체인으로 옮긴다."""
    store = KeyStore(audit=audit)
    names = store.files() if store.encrypted else []
    if store.encrypted and not names:
        out.line("옮길 키가 없습니다.")
        out.result({"moved": [], "left": []})
        return EXIT_OK
    if names:
        _need_terminal("키를 옮기는 일은 터미널에서 직접 확인해야 합니다.")
        out.guide(f"키체인으로 옮기고 파일을 지울 키: {', '.join(names)}")
        out.guide(_OLD_READERS)
        if not _confirmed(out, "옮길까요? [y/N] "):
            out.declined("옮기지 않았습니다.")
            return EXIT_FAILED
    result = store.move_files()
    if result.moved:
        out.line(f"키체인으로 옮겼습니다: {', '.join(result.moved)}")
        out.note(
            "예전 키 파일이 백업에 남아 있을 수 있습니다. 걱정되면 사이트에서 키를 새로 받아 "
            "automaticrest key set으로 넣으세요."
        )
    if result.left:
        out.line(
            f"키체인에 다른 키가 이미 있어 파일을 그대로 두었습니다: {', '.join(result.left)}. "
            "맞는 키를 automaticrest key set으로 다시 넣으면 파일이 지워집니다."
        )
    out.result(asdict(result))
    return EXIT_OK


def _key_allow(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """맥의 창으로 허락을 받는다. 그 뒤로는 창 없이 읽는다."""
    store = KeyStore(audit=audit)
    if not store.encrypted:
        raise ValueError("이 명령은 맥에서만 씁니다.")
    allowed = store.allow()
    out.line("키체인의 키를 읽을 수 있습니다." if allowed else "키체인에 넣은 키가 없습니다.")
    out.result({"allowed": allowed})
    return EXIT_OK


def _key_remove(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """보관한 키를 지운다. 확인을 받지 않는다."""
    connection = get_key_connection(args.name)
    store = KeyStore(audit=audit)
    try:
        removed = store.remove(connection.name)
    except AuditLogError as exc:
        raise CommandError(
            type(exc).__name__,
            f"{connection.title} {with_particle(connection.key_label, '은는')} 지웠습니다. {exc}",
        ) from None
    pair, text = ("을를", "지웠습니다.") if removed else ("은는", "보관하고 있지 않습니다.")
    out.line(f"{connection.title} {with_particle(connection.key_label, pair)} {text}")
    _note_environment(connection, store, out)
    out.result({"connection": connection.name, "removed": removed})
    return EXIT_OK


# limit


def _limit_show(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """연결마다 요청 한도를 한 줄에 적는다."""
    for name in CONNECTIONS:
        out.line(_limit_line(name))
    out.result({"limits": [_limit_result(name) for name in CONNECTIONS]})
    return EXIT_OK


def _limit_set(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """준 단위의 한도만 고친다."""
    changes = {unit: value for unit, value in vars(args).items() if unit in UNITS}
    if not changes:
        raise ValueError(f"고칠 한도를 주세요: {', '.join(f'--{unit}' for unit in UNITS)}")
    LimitStore().save(args.name, changes)
    out.line(_limit_line(args.name))
    out.result(_limit_result(args.name))
    return EXIT_OK


def _limit_reset(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """고친 한도를 지운다. 고친 것이 없어도 성공이다."""
    LimitStore().reset(args.name)
    out.line(_limit_line(args.name))
    out.result(_limit_result(args.name))
    return EXIT_OK


def _limit_line(name: str) -> str:
    """연결 하나의 한도를 사람이 읽는 말로 적는다."""
    store = LimitStore()
    limits = store.get(name)
    counts = {title: getattr(limits, unit) for unit, (title, _) in UNITS.items()}
    parts = [f"{title} {count:,}건" for title, count in counts.items() if count is not None]
    text = ", ".join(parts) or "없음"
    if get_connection(name).api_segments:
        text += " (API마다 따로 셈)"
    if store.changed(name):
        text += " (고침)"
    return f"{name:<12}  {text}"


def _limit_result(name: str) -> dict[str, object]:
    """연결 하나의 한도를 JSON으로 알려 줄 모양."""
    store = LimitStore()
    limits = store.get(name)
    return {
        "connection": name,
        **{unit: getattr(limits, unit) for unit in UNITS},
        "per_api": get_connection(name).api_segments > 0,
        "changed": list(store.changed(name)),
    }


# dataset


def _dataset_list(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """데이터셋마다 이름, 서비스, 내용을 한 줄에 적는다."""
    found = []
    for name, item in CATALOG.items():
        connection = item.dataset.connection
        if args.connection in (None, connection):
            out.line(f"{name:<30}  {connection:<12}  {item.title}")
            found.append({"name": name, "connection": connection, "title": item.title})
    out.result({"datasets": found})
    return EXIT_OK


def _dataset_describe(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """데이터셋의 서비스, 이용 조건, 수집 조건, 명령의 예를 적는다."""
    found = CATALOG[args.dataset]
    connection = get_connection(found.dataset.connection)
    example = _example(found)
    out.line(f"{found.dataset.name}: {found.title}")
    out.line(f"연결: {connection.name} ({connection.title}, {connection.host})")
    if connection.terms:
        out.line(f"이용 조건: {connection.terms}")
    out.line("조건:" if found.conditions else "조건: 없음")
    for condition in found.conditions:
        need = " (꼭 필요)" if condition.required else ""
        many = " 값을 여러 개 줄 수 있다." if condition.many else ""
        out.line(f"  {condition.option}{need}  {condition.text}.{many}")
        out.line(f"      예: {condition.example_text}")
    out.line(f"예: {example}")
    out.result(
        {
            "name": found.dataset.name,
            "title": found.title,
            "connection": connection.name,
            "terms": connection.terms,
            "conditions": [_described(condition) for condition in found.conditions],
            "example": example,
        }
    )
    return EXIT_OK


def _described(condition: Condition) -> dict[str, object]:
    """조건 하나를 JSON으로 알려 줄 모양."""
    return {
        "option": condition.option,
        "text": condition.text,
        "type": "integer" if condition.number else "string",
        "required": condition.required,
        "many": condition.many,
        "choices": list(condition.choices),
        "example": condition.example,
    }


def _example(found: Collection) -> str:
    """그대로 실행할 수 있는 명령의 예."""
    options = [f"{item.option} {item.example_text}" for item in found.example]
    return " ".join(["automaticrest collect", found.dataset.name, *options])


# collect, run, data


def _collect(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """데이터를 모아 저장하고, 새로 들어온 행과 바뀐 행의 수를 알린다."""
    found = CATALOG[args.dataset]
    prefix = "condition_"
    given = {
        name.removeprefix(prefix): value
        for name, value in vars(args).items()
        if name.startswith(prefix)
    }
    plan = found.plan(given)
    keys = KeyStore(audit=audit)
    _note_expiry(found.dataset.connection, keys, out)
    with _Watch(out, len(plan.pieces)) as watch:
        result = collect(
            plan,
            keys=keys,
            audit=audit,
            on_start=watch.start,
            on_piece=watch.report,
            on_send=watch.report_send,
        )
    out.line(f"모았습니다: {found.dataset.name}, {_counts(result.loaded)}")
    _changes_hint(out, found.dataset.name, result.run_id, result.loaded)
    if not result.loaded.received:
        out.note("받은 행이 없습니다. 조건을 확인하세요. 저장해 둔 행은 그대로 둡니다.")
    out.line(f"수집 번호: {result.run_id}")
    out.result(
        {
            "run_id": result.run_id,
            "dataset": found.dataset.name,
            "piece_count": len(plan.pieces),
            **asdict(result.loaded),
        }
    )
    return EXIT_OK


class _Watch:
    """수집하는 동안의 알림. 도중에 끊기면 어디까지 저장했고 어떻게 이어받는지 알린다."""

    def __init__(self, out: Output, piece_count: int, done: int = 0) -> None:
        """조각의 수와, 이미 저장한 조각의 수를 받는다."""
        self._out = out
        self._piece_count = piece_count
        self._done = done
        self._told: list[str] = []

    def start(self, run_id: str) -> None:
        """시작한 수집의 번호를 적어 둔다."""
        self._out.run_id = run_id

    def report(self, progress: Progress) -> None:
        """저장을 마친 조각을 알린다."""
        self._done += 1
        self._out.note(
            f"{progress.piece_no}/{progress.piece_count} 저장함: {_counts(progress.loaded)}"
        )

    def report_send(self, found: Sent | CollectError) -> None:
        """데이터베이스로 보낸 조각이나, 보내지 못한 까닭을 알린다. 같은 까닭은 한 번만 적는다."""
        if isinstance(found, Sent):
            lines = _sent_lines(found)
            if found.done:
                self._told = []
        else:
            lines = [
                "데이터베이스로 보내지 못했습니다. 수집은 이어서 하고, 못 보낸 조각은 나중에 다시 "
                f"보냅니다. 까닭: {masked(str(found))}"
            ]
        if lines != self._told:
            for line in lines:
                self._out.note(line)
        self._told = lines

    def __enter__(self) -> _Watch:
        """수집을 시작한다."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """오류로 끝났으면 이어받는 방법을 알린다. 오류는 그대로 올린다."""
        if kind is None or self._out.run_id is None:
            return
        if issubclass(kind, (ResumeError, RunInUseError)):
            return
        if self._done:
            self._out.note(f"조각 {self._piece_count}개 가운데 {self._done}개까지는 저장했습니다.")
        self._out.note(f"이어받으려면: automaticrest run resume {self._out.run_id}")


def _counts(loaded: Loaded) -> str:
    """받은 행의 수를 나누어 적는다."""
    parts = [
        f"새 행 {loaded.added:,}",
        f"바뀐 행 {loaded.changed:,}",
        f"그대로인 행 {loaded.unchanged:,}",
    ]
    if loaded.removed:
        parts.append(f"없어진 행 {loaded.removed:,}")
    return f"받은 행 {loaded.received:,}개({', '.join(parts)})"


def _run_show(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """마지막 수집부터 시각, 데이터셋, 끝난 조각, 행의 수, 조건을 적는다."""
    records = DataStore().runs(args.limit)
    if not records:
        out.line("아직 수집한 기록이 없습니다.")
    for record in records:
        for line in _run_lines(record):
            out.line(line)
    out.result({"runs": [_run_result(record) for record in records]})
    return EXIT_OK


def _run_resume(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """끊긴 수집의 남은 조각을 받고, 이번에 저장한 행의 수를 알린다."""
    store = DataStore()
    if args.run_id is None:
        record = store.last_unfinished()
        if record is None:
            raise CommandError(
                "NothingToResume",
                "이어받을 수집이 없습니다. 끝나지 않은 수집이 없거나, 지금 돌고 있습니다.",
            )
    else:
        record = store.run(args.run_id)
        if record is None:
            raise ValueError("그런 번호의 수집이 없습니다. automaticrest run show 명령으로 보세요.")
    keys = KeyStore(audit=audit)
    count, done = record.piece_count, record.pieces_done
    if done == count:
        out.line(f"이미 끝난 수집입니다: {record.run_id}")
    else:
        out.note(f"이어받습니다: {record.dataset}, 조각 {count}개 가운데 {count - done}개 남음")
        if record.dataset in CATALOG:
            _note_expiry(CATALOG[record.dataset].dataset.connection, keys, out)
    with _Watch(out, count, done) as watch:
        watch.start(record.run_id)
        result = resume(
            record.run_id,
            keys=keys,
            audit=audit,
            on_piece=watch.report,
            on_send=watch.report_send,
        )
    if done != count:
        out.line(f"모았습니다: {record.dataset}, {_counts(result.loaded)}")
        _changes_hint(out, record.dataset, record.run_id, result.loaded)
        out.line(f"수집 번호: {record.run_id}")
    out.result(
        {
            "run_id": record.run_id,
            "dataset": record.dataset,
            "piece_count": count,
            "pieces_skipped": done,
            **asdict(result.loaded),
        }
    )
    return EXIT_OK


def _run_lines(record: RunRecord) -> list[str]:
    """수집 하나를 두 줄로 적는다."""
    time = datetime.fromisoformat(record.started_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    pieces = f"조각 {record.pieces_done}/{record.piece_count}"
    conditions = json.dumps(record.conditions, ensure_ascii=False)
    return [
        f"{time}  {record.dataset}  {pieces}  {_counts(record.loaded)}",
        f"    {record.run_id}  {conditions}",
    ]


def _run_result(record: RunRecord) -> dict[str, object]:
    """수집 하나를 JSON으로 알려 줄 모양."""
    loaded = asdict(record.loaded)
    del loaded["removed"]
    return {
        "run_id": record.run_id,
        "dataset": record.dataset,
        "conditions": record.conditions,
        "piece_count": record.piece_count,
        "pieces_done": record.pieces_done,
        "started_at": record.started_at,
        **loaded,
    }


def _data_show(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """저장한 행을 앞에서부터 한 칸에 한 줄씩 적는다. 빈 칸은 건너뛴다."""
    rows = DataStore().rows(CATALOG[args.dataset].dataset, args.limit)
    for number, row in enumerate(rows, start=1):
        out.line(f"[{number}]")
        for name, value in row.items():
            if value is not None:
                out.line(f"  {name}: {_one_line(value)}")
    out.result({"dataset": args.dataset, "rows": rows})
    return EXIT_OK


def _changes_hint(out: Output, dataset: str, run_id: str, loaded: Loaded) -> None:
    """바뀌거나 없어진 행이 있을 때만 변경 내용을 보는 명령을 한 줄로 알린다."""
    if loaded.changed or loaded.removed:
        out.line(f"바뀐 내용을 보려면: automaticrest data changes {dataset} --run {run_id}")


def _data_changes(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """수집이 바꾼 행과 없어지거나 새로 생긴 행을 한 칸에 한 줄씩 적는다."""
    found = DataStore().changes(CATALOG[args.dataset].dataset, args.run_id, args.limit)
    if not (found.changed or found.added or found.disappeared):
        out.line("보여 줄 변경이 없습니다.")
    if found.changed:
        out.line("바뀐 행:")
        for number, change in enumerate(found.changed, start=1):
            key = ", ".join(f"{name}={_shown(value)}" for name, value in change.key.items())
            out.line(f"[{number}] {key}")
            for column in change.columns:
                out.line(f"  {column.column}: {_shown(column.old)} → {_shown(column.new)}")
    for title, rows in (("없어진 행:", found.disappeared), ("새로 생긴 행:", found.added)):
        if rows:
            out.line(title)
            for number, row in enumerate(rows, start=1):
                out.line(f"[{number}]")
                for name, value in row.items():
                    if value is not None:
                        out.line(f"  {name}: {_one_line(value)}")
    out.result(
        {
            "dataset": args.dataset,
            "run_id": found.run_id,
            "changed": [asdict(change) for change in found.changed],
            "added": found.added,
            "disappeared": found.disappeared,
        }
    )
    return EXIT_OK


def _shown(value: str | None) -> str:
    """없는 값은 없다고 적고, 있는 값은 한 줄로 적는다."""
    return "(없음)" if value is None else _one_line(value)


def _one_line(text: str) -> str:
    """받은 글의 줄바꿈을 빈칸으로 바꾼다."""
    return " ".join(text.splitlines())


def _data_export(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """저장한 데이터를 CSV로 내보낸다. 이미 있는 파일은 `--overwrite`가 있어야 바꾼다."""
    path: Path = args.path
    if path.exists() and not args.overwrite:
        raise CommandError(
            "FileExistsError", f"파일이 이미 있습니다. 바꾸려면 --overwrite를 주세요: {path}"
        )
    DataStore().export_csv(CATALOG[args.dataset].dataset, path)
    out.line(f"내보냈습니다: {path}")
    out.result({"dataset": args.dataset, "path": str(path.absolute())})
    return EXIT_OK


# db


def _db_status(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """연결, 주소, 토큰의 상태와 데이터셋마다 보낼 조각과 보낸 조각의 수를 적는다."""
    connection = get_connection(DATABASE)
    connections = ConnectionStore(audit=audit)
    enabled, address = connections.is_enabled(DATABASE), connections.address(DATABASE)
    key = KeyStore(audit=audit).find(DATABASE)
    store = DataStore()
    reasons = {name: answer.message for name, answer in store.sent_as([WAITING], 1000)}
    out.line(f"연결: {'켜짐' if enabled else '꺼짐'}, {address}")
    out.line(f"토큰: {_key_state(connection, key)}")
    datasets = []
    for name, counts in store.sending_counts().items():
        found = {
            "dataset": name,
            "left": counts.get(PENDING, 0) + counts.get(WAITING, 0),
            "done": sum(counts.get(status, 0) for status in DONE),
            "problems": sum(counts.get(status, 0) for status in PROBLEMS),
            "waiting": reasons.get(name),
        }
        datasets.append(found)
        text = f"{name:<30}  보낼 조각 {found['left']:,}  보낸 조각 {found['done']:,}"
        if found["problems"]:
            text += f"  보내지 못한 조각 {found['problems']:,}"
        out.line(text)
        if found["waiting"]:
            out.line(f"  서버에서 확인을 기다림: {_one_line(str(found['waiting']))}")
    problems = store.sent_as(PROBLEMS, 20)
    if problems:
        out.line("보내지 못한 조각(마지막 20개까지):")
    for name, answer in problems:
        out.line(f"  {name} {answer.run_id} 조각 {answer.piece_no}: {_problem_text(answer)}")
    out.result(
        {
            "enabled": enabled,
            "address": address,
            "has_token": key is not None,
            "datasets": datasets,
            "problems": [{"dataset": name, **asdict(answer)} for name, answer in problems],
        }
    )
    return EXIT_OK


def _db_address(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """서버의 주소를 보여 주거나 바꾼다. 바꾸면 연결이 꺼지므로 다시 켜야 한다."""
    connections = ConnectionStore(audit=audit)
    if args.address is not None:
        was_enabled = connections.is_enabled(DATABASE)
        try:
            connections.move(DATABASE, args.address)
        except OSError as exc:
            raise _state_error(exc) from None
        if was_enabled and not connections.is_enabled(DATABASE):
            out.note(
                "주소가 바뀌어 연결을 껐습니다. automaticrest connection enable db 명령으로 다시 "
                "켜세요. 다른 데이터베이스로 바꾼 것이면 automaticrest db send --from-start로 "
                "처음부터 보냅니다."
            )
    address = connections.address(DATABASE)
    out.line(address)
    out.result({"address": address, "enabled": connections.is_enabled(DATABASE)})
    return EXIT_OK


def _db_send(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """아직 보내지 않은 조각을 데이터셋마다 차례로 모두 보낸다.

    서버가 요청은 받았지만 어떤 조각을 받지 않았으면, 다른 데이터셋을 마저 보내고 오류로 끝낸다.
    """
    store = DataStore()
    names = list(dict.fromkeys(args.datasets)) or [
        name for name in store.sending_counts() if name in CATALOG
    ]
    results = []
    refused: ApiError | None = None
    for name in names:
        dataset = CATALOG[name].dataset
        sender = PieceSender(dataset, store=store, keys=KeyStore(audit=audit), audit=audit)
        with store.sending(dataset, 0.0) as mine:
            if not mine:
                raise CommandError(
                    "SendingElsewhere", f"지금 다른 곳에서 보내고 있는 데이터셋입니다: {name}"
                )
            if args.from_start:
                store.send_again(dataset)
            total = Sent(name)
            try:
                for sent in sender.send_all():
                    total += sent
                    for line in _sent_lines(sent):
                        out.note(line)
            except ApiError as exc:
                if exc.status != ANSWERED:
                    raise
                refused = refused or exc
                out.note(masked(f"서버가 받지 않은 조각이 있습니다: {name}, {_one_line(str(exc))}"))
        out.line(f"{name}: 조각 {total.done:,}개를 보냈습니다.")
        results.append(asdict(total))
    if refused is not None:
        raise refused
    if not names:
        out.line("보낼 데이터가 없습니다.")
    out.result({"datasets": results})
    return EXIT_OK


def _db_watch(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """멈출 때까지 저장소를 보며 남은 조각을 보낸다. 줄마다 앞에 이 PC의 시각을 적는다."""
    connections = ConnectionStore(audit=audit)
    told: set[str] = set()

    def tell(line: str) -> None:
        out.note(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}")

    def report(found: Sent | CollectError) -> None:
        if isinstance(found, Sent):
            # 서버의 알림은 답마다 붙어 오므로 한 번만 적는다.
            news = [note for note in found.notes if note not in told]
            told.update(news)
            after = "데이터베이스 화면에서 확인하면 저절로 이어서 보냅니다."
            lines = _sent_lines(replace(found, notes=news), after)
        else:
            lines = [
                masked(f"보내지 못했습니다. 나중에 다시 보냅니다. 까닭: {_one_line(str(found))}")
            ]
        for line in lines:
            tell(line)

    sending = StandingSending(
        {name: collection.dataset for name, collection in CATALOG.items()},
        keys=KeyStore(audit=audit),
        audit=audit,
        connections=connections,
        on_send=report,
    )
    tell("보내기를 켰습니다. Ctrl+C를 누르면 멈춥니다.")
    if not connections.is_enabled(DATABASE):
        tell(f"연결이 꺼져 있습니다. automaticrest connection enable {DATABASE}로 켜면 보냅니다.")
    while True:
        time.sleep(sending.step())


def _sent_lines(sent: Sent, after_waiting: str = _SEND_LATER) -> list[str]:
    """요청 하나의 결과를 사람이 읽는 말로 적는다. `after_waiting`은 확인을 기다릴 때 할 일이다."""
    lines = []
    if sent.done:
        lines.append(f"데이터베이스로 보냄: {sent.dataset} 조각 {sent.done:,}개")
    if sent.left_out:
        lines.append(f"데이터베이스가 틀렸다고 뺀 행: {sent.dataset} {sent.left_out:,}개")
    if sent.waiting:
        lines.append(
            f"데이터베이스에서 확인을 기다림: {sent.dataset}, {_one_line(sent.waiting)}. "
            f"{after_waiting}"
        )
    lines += [
        f"보내지 못한 조각: {sent.dataset} {answer.run_id} 조각 {answer.piece_no}, "
        f"{_problem_text(answer)}"
        for answer in sent.problems
    ]
    lines += [f"데이터베이스의 알림: {_one_line(note)}" for note in sent.notes]
    return [masked(line) for line in lines]


def _problem_text(answer: Answer) -> str:
    """조각을 보내지 못한 까닭."""
    text = _PROBLEM_LABELS.get(answer.status, answer.status)
    return f"{text}. {_one_line(answer.message)}" if answer.message else text


# audit


def _audit_show(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """감사 로그의 마지막 기록을 한 줄에 하나씩 보여 준다."""
    records = audit.read(args.limit)
    if not records:
        out.line("아직 기록이 없습니다.")
    for record in records:
        out.line(_audit_line(record))
    out.result({"records": [_audit_result(record) for record in records]})
    return EXIT_OK


def _audit_result(record: AuditRecord) -> dict[str, object]:
    """기록 하나를 JSON으로 알려 줄 모양. 읽을 수 없는 기록은 글자 그대로 담는다."""
    try:
        body = json.loads(record.body)
    except ValueError:
        body = record.body
    return {"seq": record.seq, "body": body}


def _audit_line(record: AuditRecord) -> str:
    """기록 하나를 번호, 시각(이 컴퓨터의 시간대), 한 일, 연결, 자세한 것, 계정으로 적는다."""
    try:
        body: dict[str, Any] = json.loads(record.body)
        time = datetime.fromisoformat(body["time"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        action, result, actor = body["action"], body["result"], body["actor"]
        columns = [
            time,
            _AUDIT_LABELS.get((action, result), f"{action} {result}"),
            body.get("connection", ""),
            _audit_details(body),
            f"{actor['account']}({actor['via']})",
        ]
    except (ValueError, LookupError, TypeError):
        columns = [record.body]
    return "  ".join([f"{record.seq:>6}", *(column for column in columns if column)])


def _audit_details(body: Mapping[str, Any]) -> str:
    """수집의 조각, 몇 번째 시도인지, HTTP 상태, 크기, 걸린 시간, 오류의 종류를 잇는다."""
    details = []
    if "run_id" in body:
        details.append(f"{body['dataset']} {body['run_id']} 조각 {body['piece_no']}")
    if body.get("attempt", 1) > 1:
        details.append(f"{body['attempt']}번째 시도")
    if "status" in body:
        details.append(f"HTTP {body['status']}")
    if "received_bytes" in body:
        details.append(f"{body['received_bytes']:,}바이트")
    if "error" in body:
        cause = f"({body['cause']})" if "cause" in body else ""
        details.append(f"{body['error']}{cause}")
    if "elapsed_ms" in body:
        details.append(f"{body['elapsed_ms']:,}ms")
    return ", ".join(details)


def _audit_verify(args: argparse.Namespace, out: Output, audit: AuditLog) -> int:
    """감사 로그를 검사한다. 어긋나거나 확인할 수 없으면 실패로 끝난다."""
    check = audit.verify()
    if check.status != "ok":
        name, state = (
            ("AuditLogBroken", "어긋남")
            if check.status == "broken"
            else ("AuditLogUnknown", "확인할 수 없음")
        )
        raise CommandError(name, f"{state}: {check.message}")
    out.line(check.message)
    out.result({"count": check.count, "message": check.message})
    return EXIT_OK
