"""`automaticrest` 명령 — 연결을 보고, 켜고, 끈다. 감사 로그를 보고 검사한다."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from automaticrest.audit import AuditLog, AuditLogError, AuditRecord
from automaticrest.connections import CONNECTIONS, Connection, ConnectionStore, get_connection

EXIT_OK = 0
EXIT_FAILED = 1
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
    ("audit.read", "done"): "감사 로그 봄",
    ("audit.mark", "missing"): "마지막 표시 없음",
    ("audit.mark", "mismatch"): "마지막 표시와 다름",
}


def main(argv: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다."""
    args = _parser().parse_args(argv)
    audit = AuditLog(via="command")
    store = ConnectionStore(audit=audit)
    try:
        if args.command == "audit":
            return (
                _audit_verify(audit) if args.action == "verify" else _audit_show(audit, args.limit)
            )
        if args.action == "list":
            return _list(store)
        connection = get_connection(args.name)
        if args.action == "enable":
            return _enable(store, connection)
        return _disable(store, connection)
    except AuditLogError as exc:
        print(exc, file=sys.stderr)
        return EXIT_FAILED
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
    audit = commands.add_parser("audit", help="감사 로그를 보고 검사한다")
    audit_actions = audit.add_subparsers(dest="action", required=True, metavar="동작")
    show = audit_actions.add_parser("show", help="마지막 기록을 본다")
    show.add_argument(
        "--limit", type=_positive_int, default=20, metavar="개수", help="볼 기록의 수(기본 20)"
    )
    audit_actions.add_parser("verify", help="기록이 빠지거나 바뀌지 않았는지 검사한다")
    return parser


def _positive_int(text: str) -> int:
    """1 이상의 정수만 받는 명령 인자."""
    value = int(text)
    if value < 1:
        raise ValueError(text)
    return value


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
    try:
        store.disable(connection.name)
    except AuditLogError as exc:
        print(f"{connection.title} 연결은 껐습니다. {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"{connection.title} 연결을 껐습니다.")
    return EXIT_OK


def _audit_show(audit: AuditLog, limit: int) -> int:
    """감사 로그의 마지막 기록을 한 줄에 하나씩 보여 준다."""
    records = audit.read(limit)
    if not records:
        print("아직 기록이 없습니다.")
    for record in records:
        print(_audit_line(record))
    return EXIT_OK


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


def _audit_details(body: dict[str, Any]) -> str:
    """수집의 조각, HTTP 상태, 크기, 걸린 시간, 오류의 종류 가운데 기록에 있는 것을 잇는다."""
    details = []
    if "run_id" in body:
        details.append(f"{body['dataset']} {body['run_id']} 조각 {body['piece_no']}")
    if "status" in body:
        details.append(f"HTTP {body['status']}")
    if "received_bytes" in body:
        details.append(f"{body['received_bytes']:,}바이트")
    if "error" in body:
        details.append(str(body["error"]))
    if "elapsed_ms" in body:
        details.append(f"{body['elapsed_ms']:,}ms")
    return ", ".join(details)


def _audit_verify(audit: AuditLog) -> int:
    """감사 로그를 검사한다. 어긋나거나 확인할 수 없으면 실패로 끝난다."""
    check = audit.verify()
    if check.status == "ok":
        print(check.message)
        return EXIT_OK
    state = "어긋남" if check.status == "broken" else "확인할 수 없음"
    print(f"{state}: {check.message}", file=sys.stderr)
    return EXIT_FAILED
