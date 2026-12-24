"""`automaticrest` 명령 — 연결을 보고, 켜고, 끈다."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from automaticrest.connections import CONNECTIONS, Connection, ConnectionStore, get_connection

EXIT_OK = 0
EXIT_FAILED = 1
_YES = frozenset({"y", "yes"})


def main(argv: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다."""
    args = _parser().parse_args(argv)
    store = ConnectionStore()
    try:
        if args.action == "list":
            return _list(store)
        connection = get_connection(args.name)
        if args.action == "enable":
            return _enable(store, connection)
        return _disable(store, connection)
    except OSError as exc:
        print(f"연결 상태를 저장하지 못했습니다: {exc}", file=sys.stderr)
        return EXIT_FAILED


def _parser() -> argparse.ArgumentParser:
    """명령의 인자를 정한다."""
    parser = argparse.ArgumentParser(
        prog="automaticrest", description="외부 API에서 데이터를 가져와 저장하는 도구"
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="명령")
    connection = commands.add_parser("connection", help="연결을 보고, 켜고, 끈다")
    actions = connection.add_subparsers(dest="action", required=True, metavar="동작")
    actions.add_parser("list", help="연결과 켜짐 상태를 본다")
    for action, text in (("enable", "연결을 켠다"), ("disable", "연결을 끈다")):
        command = actions.add_parser(action, help=text)
        command.add_argument("name", choices=list(CONNECTIONS), metavar="이름", help="연결 이름")
    return parser


def _list(store: ConnectionStore) -> int:
    """연결마다 켜짐 여부, 이름, 호스트, 서비스를 한 줄에 적는다."""
    for connection in CONNECTIONS.values():
        state = "켜짐" if store.is_enabled(connection.name) else "꺼짐"
        print(f"{state}  {connection.name:<12}  {connection.host:<22}  {connection.title}")
    return EXIT_OK


def _enable(store: ConnectionStore, connection: Connection) -> int:
    """터미널에서 사람에게 확인을 받은 뒤 연결을 켠다."""
    if store.is_enabled(connection.name):
        print(f"{connection.title} 연결은 이미 켜져 있습니다.")
        return EXIT_OK
    if sys.stdin is None or not sys.stdin.isatty():
        print("연결을 켜는 일은 터미널에서 직접 확인해야 합니다.", file=sys.stderr)
        return EXIT_FAILED
    print(f"{connection.title} 연결을 켜면 {connection.host}에 요청을 보낼 수 있습니다.")
    try:
        answer = input("켤까요? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in _YES:
        print("켜지 않았습니다.")
        return EXIT_FAILED
    store.enable(connection.name)
    print(f"{connection.title} 연결을 켰습니다.")
    return EXIT_OK


def _disable(store: ConnectionStore, connection: Connection) -> int:
    """연결을 끈다. 확인을 받지 않는다."""
    store.disable(connection.name)
    print(f"{connection.title} 연결을 껐습니다.")
    return EXIT_OK
