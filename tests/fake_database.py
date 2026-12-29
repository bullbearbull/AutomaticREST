"""조각을 받는 데이터베이스 서버의 대역 — 이 PC의 빈 포트에서 실제 HTTP로 듣는다.

보내는 쪽이 지켜야 할 모양을 하나하나 검사하고, 맞는 조각의 행만 표에 넣는다. `upsert`이면 열쇠의
값마다 한 행을 덮어쓰고, `replace`이면 온 행에 나온 열쇠의 값마다 표의 행을 온 행으로 모두 바꾼다.
형식에 맞지 않은 것은 `problems`에 적는다. 서버를 끄고 켜도 넣은 것은 남는다.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOKEN = "zq7xk2wv9mj4ht6rp3ny8gs5lu0ozqxw"
PLACE = "/v1/batches/pieces"
DESCRIPTIONS_PLACE = "/v1/batches/datasets"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(\+\d\d:\d\d|Z)")
#: 칸마다 (꼭 있어야 하는 것, 있어도 되는 것). 그 밖의 칸이 있으면 받지 않는다.
_BUNDLE = {"format_version", "source", "tables"}, {"notes"}
_SOURCE = (
    {"service", "dataset", "run_id", "piece_no", "slice", "collected_at", "content_sha256"},
    {"service_version", "anchor"},
)
_TABLE = (
    {
        "target_table",
        "increment_mode",
        "primary_key",
        "upsert_keys",
        "rows_read",
        "row_count",
        "columns",
    },
    {"quarantined", "superseded", "foreign_keys"},
)
_DESCRIBED = {"dataset", "target"}, {"label", "row_meaning", "description", "renewed", "columns"}
_DESCRIBED_COLUMN = (
    {"name"},
    {"label", "description", "unit", "type", "sensitivity", "replacement", "reason"},
)
_COLUMN = {"target_column", "type"}, {"source_column", "nullable", "sensitivity", "pii_types"}

Row = dict[str, Any]
Answer = tuple[int, dict[str, Any] | None]


class FakeDatabase:
    """서버의 상태. 테스트는 이것을 고쳐 서버가 하는 일을 바꾼다."""

    def __init__(self) -> None:
        #: 받은 요청마다 압축을 푼 본문, 머리글, 담긴 조각의 번호, 감사 로그의 끝.
        self.bodies: list[bytes] = []
        self.headers: list[dict[str, str]] = []
        self.batches: list[list[tuple[str, int]]] = []
        self.anchors: list[dict[str, Any] | None] = []
        #: 형식에 맞지 않은 것. 비어 있어야 한다.
        self.problems: list[str] = []
        #: 처음 보는 모양의 표를 바로 받을지. 거짓이면 사람이 `confirm`할 때까지 기다리게 한다.
        self.confirms_at_once = True
        #: 넣은 뒤에 답하지 않고 연결을 끊을 횟수.
        self.lost_replies = 0
        #: 이보다 큰 본문은 받지 않는다.
        self.most_bytes = 50 * 1024 * 1024
        #: 요청 전체를 이 답으로 돌려보낸다.
        self.failing: Answer | None = None
        #: 이 조각들의 답에 덧쓸 것. 들어 있으면 넣지 않는다.
        self.forced: dict[int, dict[str, Any]] = {}
        #: 알려 온 이름과 뜻. 받은 차례대로, 그때까지 받은 조각의 요청 수와 함께 둔다.
        self.described: list[tuple[int, dict[str, Any]]] = []
        #: 이름과 뜻을 알려 오면 이 답을 돌려준다. 받을 자리가 없는 서버이면 404다.
        self.refuses_descriptions: Answer | None = None
        #: 답에 붙일 알림.
        self.notes: list[dict[str, str]] = []
        self.port = 0
        #: 표마다, 열쇠의 값에 (수집한 시각, 수집 번호, 조각 번호, 행들).
        self._tables: dict[str, dict[tuple[str, ...], tuple[str, str, int, list[Row]]]] = {}
        self._columns: dict[str, dict[str, str]] = {}
        self._waiting: set[tuple[str, str]] = set()
        self._pieces: dict[tuple[str, int], tuple[str, dict[str, Any]]] = {}

    @property
    def address(self) -> str:
        """이 서버의 주소."""
        return f"http://127.0.0.1:{self.port}"

    def confirm(self) -> None:
        """사람이 기다리던 컬럼을 모두 확인한다."""
        for table, column in self._waiting:
            self._columns.setdefault(table, {})[column] = ""
        self._waiting = set()

    def rows(self, table: str) -> list[Row]:
        """표에 들어 있는 모든 행을, 원본의 칸 이름으로 바꿔 돌려준다."""
        names = self._columns.get(table, {})
        rows = [row for *_, group in self._tables.get(table, {}).values() for row in group]
        return [{source: row.get(name) for name, source in names.items()} for row in rows]

    def answer(self, headers: dict[str, str], body: bytes) -> Answer:
        """요청 하나에 (상태 코드, 답)을 돌려준다."""
        self.headers.append(headers)
        if headers.get("authorization") != f"Bearer {TOKEN}":
            return 401, _error("not_authenticated", "토큰이 맞지 않습니다.", "새로 발급하세요.")
        if self.failing is not None:
            return self.failing
        if len(body) > self.most_bytes:
            return 413, _error("too_large", "요청이 너무 큽니다.", "나눠 보내세요.")
        self._check(headers.get("content-type") == "application/x-ndjson", "Content-Type")
        self._check(headers.get("content-encoding") == "gzip", "Content-Encoding")
        text = gzip.decompress(body)
        self.bodies.append(text)
        *lines, last = text.split(b"\n")
        self._check(last == b"", "마지막 줄의 줄바꿈")
        pieces: list[tuple[dict[str, Any], list[bytes]]] = []
        for line in lines:
            if line.startswith(b"{"):
                pieces.append((json.loads(line), []))
            else:
                pieces[-1][1].append(line)
        sources = [bundle["source"] for bundle, _ in pieces]
        self.batches.append([(each["run_id"], each["piece_no"]) for each in sources])
        self.anchors.append(sources[0]["anchor"])
        self._check(1 <= len(pieces) <= 100, "조각의 수")
        self._check(all(each["anchor"] == sources[0]["anchor"] for each in sources), "anchor")
        answers = [{"index": n, **self._piece(*piece)} for n, piece in enumerate(pieces)]
        data = {"pieces": answers}
        return 200, {"request_id": "req_1", "ok": True, "data": data, "notes": self.notes}

    def describe(self, headers: dict[str, str], body: bytes) -> Answer:
        """데이터셋의 이름과 뜻을 알리는 요청에 (상태 코드, 답)을 돌려준다."""
        found = self.failing or self.refuses_descriptions
        if found is not None:
            return found
        if headers.get("authorization") != f"Bearer {TOKEN}":
            return 401, _error("not_authenticated", "토큰이 맞지 않습니다.", "새로 발급하세요.")
        self._check(headers.get("content-type") == "application/json", "Content-Type")
        told = json.loads(body)
        self._check(set(told) == {"format_version", "service", "datasets"}, "설명")
        for one in told["datasets"]:
            self._check_described(one)
            self.described.append((len(self.batches), one))
        return 200, {"ok": True, "data": {"described": len(told["datasets"])}, "notes": []}

    def _check_described(self, one: dict[str, Any]) -> None:
        columns = one.get("columns", [])
        names = [column["name"] for column in columns]
        self._check(_has(one, _DESCRIBED), "설명의 데이터")
        self._check(all(_has(column, _DESCRIBED_COLUMN) for column in columns), "설명의 컬럼")
        self._check(len(set(names)) == len(names), "설명의 컬럼 이름")
        self._check(set(one.get("renewed", [])) <= set(names), "renewed")
        for each in (one, *columns):
            for name, most in (("label", 60), ("row_meaning", 60), ("description", 1000)):
                self._check(len(each.get(name, "")) <= most, f"{name}의 길이")
        for column in columns:
            is_kept = column.get("replacement") == "keep"
            self._check(is_kept == bool(column.get("reason")), "reason")

    def _check(self, right: bool, what: str) -> bool:
        if not right:
            self.problems.append(what)
        return right

    def _piece(self, bundle: dict[str, Any], lines: list[bytes]) -> dict[str, Any]:
        """조각 하나를 검사하고 넣는다."""
        source, (table,) = bundle["source"], bundle["tables"]
        number = (source["run_id"], source["piece_no"])
        reply: dict[str, Any] = {"run_id": number[0], "piece_no": number[1], "batch_id": None}
        if not self._check_shape(bundle, lines):
            return {**reply, **_error("invalid_request", "모양이 틀렸습니다.", "고치세요.")}
        same = {name: value for name, value in bundle.items() if name != "notes"}
        same["source"] = {**source, "anchor": None, "service_version": None}
        content = json.dumps(same, sort_keys=True)
        if number in self._pieces:
            before, first = self._pieces[number]
            text = "같은 번호로 다른 내용이 왔습니다."
            wrong = _error("conflict", text, "", "source.piece_no")
            return first if before == content else {**reply, **wrong}
        if number[1] in self.forced:
            return {**reply, **self.forced[number[1]]}
        reply |= {"reasons": [], "columns": [], "report": {"rejected": {}}}
        name = table["target_table"]
        columns = {each["target_column"]: each["source_column"] for each in table["columns"]}
        new = [column for column in columns if column not in self._columns.get(name, {})]
        if new and not self.confirms_at_once:
            self._waiting |= {(name, column) for column in new}
            reason = "new_columns" if name in self._columns else "new_table"
            return {**reply, "state": "waiting", "reasons": [reason], "columns": new}
        self._columns.setdefault(name, {}).update(columns)
        reply |= {"batch_id": len(self._pieces) + 1, "state": self._load(source, table, lines)}
        self._pieces[number] = (content, reply)
        return reply

    def _load(self, source: dict[str, Any], table: dict[str, Any], lines: list[bytes]) -> str:
        """열쇠의 값마다 표의 행을 온 행으로 바꾼다. 더 나중에 수집한 조각의 행은 그대로 둔다."""
        name, collected_at = table["target_table"], source["collected_at"]
        columns = [each["target_column"] for each in table["columns"]]
        groups: dict[tuple[str, ...], list[Row]] = defaultdict(list)
        for line in lines:
            row = dict(zip(columns, json.loads(line), strict=True))
            groups[tuple(row[each] for each in table["upsert_keys"])].append(row)
        kept = self._tables.setdefault(name, {})
        origin = source["run_id"], source["piece_no"]
        for key, rows in groups.items():
            before = kept.get(key)
            if before is not None and before[0] > collected_at:
                continue
            split = before is not None and before[1] == origin[0] and before[2] != origin[1]
            self._check(not split or table["increment_mode"] == "upsert", "나눠 보낸 묶음")
            kept[key] = (collected_at, *origin, rows)
        return "loaded"

    def _check_shape(self, bundle: dict[str, Any], lines: list[bytes]) -> bool:
        """묶음과 행이 정해진 모양인지 본다."""
        source, (table,) = bundle["source"], bundle["tables"]
        columns, keys = table["columns"], table["upsert_keys"]
        names = [column["target_column"] for column in columns]
        rows = [json.loads(line) for line in lines]
        content = b"".join(line + b"\n" for line in lines)
        places = [names.index(key) for key in keys]
        values = [tuple(row[place] for place in places) for row in rows]
        is_group = table["increment_mode"] == "replace"
        checks = {
            "묶음의 칸": _has(bundle, _BUNDLE) and bundle["format_version"] == "1",
            "notes": 0 < len(bundle.get("notes", "-")) <= 500,
            "source의 칸": _has(source, _SOURCE),
            "service": source["service"] == "rest",
            "run_id": re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", source["run_id"]) is not None,
            "piece_no": type(source["piece_no"]) is int and source["piece_no"] >= 1,
            "slice": 1 <= len(source["slice"]) <= 500,
            "collected_at": _TIME.fullmatch(source["collected_at"]) is not None,
            "content_sha256": source["content_sha256"] == hashlib.sha256(content).hexdigest(),
            "tables의 칸": _has(table, _TABLE),
            "columns의 칸": all(_has(column, _COLUMN) for column in columns),
            "이름": all(_NAME.fullmatch(name) for name in (table["target_table"], *names)),
            "겹친 이름": len(set(names)) == len(names) <= 300,
            "타입": all(column["type"] == "text" for column in columns),
            "방법": table["increment_mode"] in ("upsert", "replace"),
            "열쇠": len(keys) > 0 and table["primary_key"] == ([] if is_group else keys),
            "행의 수": len(lines) == table["row_count"] == table["rows_read"] > 0,
            "행의 칸": all(type(row) is list and len(row) == len(names) for row in rows),
            "행의 값": all(cell is None or type(cell) is str for row in rows for cell in row),
            "열쇠의 값": not any(None in value for value in values),
            "겹친 열쇠": is_group or len(set(values)) == len(values),
        }
        wrong = [what for what, right in checks.items() if not right]
        self.problems += wrong
        return not wrong


def _has(found: dict[str, Any], names: tuple[set[str], set[str]]) -> bool:
    """꼭 있어야 하는 칸이 모두 있고 모르는 칸이 없는지 본다."""
    needed, allowed = names
    return needed <= set(found) <= needed | allowed


def _error(code: str, message: str, what_to_do: str, where: str | None = None) -> dict[str, Any]:
    error = {"code": code, "message": message, "where": where, "what_to_do": what_to_do}
    return {"ok": False, "error": {**error, "retry": "after_fix"}}


@contextmanager
def running(database: FakeDatabase) -> Iterator[FakeDatabase]:
    """서버를 켜 둔다. 한 번 켰던 서버는 같은 포트에서 다시 켠다."""

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {name.lower(): value for name, value in self.headers.items()}
            places = {PLACE: database.answer, DESCRIPTIONS_PLACE: database.describe}
            answer = places.get(self.path)
            status, reply = (404, None) if answer is None else answer(headers, body)
            if self.path == PLACE and status == 200 and database.lost_replies:
                database.lost_replies -= 1
                return
            content = b"" if reply is None else json.dumps(reply, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            """화면에 적지 않는다."""

    server = ThreadingHTTPServer(("127.0.0.1", database.port), _Handler)
    database.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield database
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
