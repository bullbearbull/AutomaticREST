"""수집 실행 — 조각을 차례로 받아 저장소에 넘긴다. 끊긴 수집은 남은 조각부터 이어받는다."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Container
from dataclasses import dataclass
from datetime import datetime, timezone

from automaticrest.audit import AuditLog, PieceRef
from automaticrest.catalog import CATALOG
from automaticrest.collect.client import CollectError, RateLimiter, mask_secret_in_rows
from automaticrest.datasets import Plan
from automaticrest.keys import KeyStore
from automaticrest.load import DataStore, Loaded, RunRecord
from automaticrest.outbound import Outbound


class ResumeError(CollectError):
    """수집을 이어받을 수 없을 때."""


@dataclass(frozen=True)
class RunResult:
    """수집 하나의 번호와 이번에 저장한 결과."""

    run_id: str
    loaded: Loaded


@dataclass(frozen=True)
class Progress:
    """방금 저장을 마친 조각."""

    run_id: str
    piece_no: int
    piece_count: int
    loaded: Loaded


def collect(
    plan: Plan,
    *,
    store: DataStore | None = None,
    limiter: RateLimiter | None = None,
    keys: KeyStore | None = None,
    audit: AuditLog | None = None,
    on_start: Callable[[str], None] | None = None,
    on_piece: Callable[[Progress], None] | None = None,
) -> RunResult:
    """수집 계획의 조각을 차례로 받아 저장한다. 요청은 켠 연결로만 나간다.

    API 키는 환경 변수, 보관한 키의 차례로 찾고, 없으면 시작하기 전에 `MissingApiKeyError`를
    낸다. 조각마다 받은 행을 한 번에 저장하므로, 도중에 오류가 나면 그 전까지 끝난 조각만
    남는다. `resume`으로 남은 조각을 이어받을 수 있다. 같은 수집을 다시 실행하면 처음부터
    받지만, 이미 있는 행이 두 번 들어가지는 않는다.

    요청 한도는 출구가 지키므로 `limiter`를 주지 않으면 요청 사이에 더 기다리지 않는다.
    시작하면 `on_start`에 수집 번호를 넘기고, 조각을 저장할 때마다 `on_piece`를 부른다.
    """
    store = DataStore() if store is None else store
    key = _usable_key(plan, keys)
    run_id = f"run_{secrets.token_hex(16)}"
    with store.running(run_id):
        store.start_run(plan.dataset, run_id, plan.conditions, len(plan.pieces))
        if on_start is not None:
            on_start(run_id)
        return _fetch(plan, run_id, (), store, limiter, key, audit, on_piece)


def resume(
    run_id: str,
    *,
    store: DataStore | None = None,
    limiter: RateLimiter | None = None,
    keys: KeyStore | None = None,
    audit: AuditLog | None = None,
    on_piece: Callable[[Progress], None] | None = None,
) -> RunResult:
    """끝나지 않은 수집에서 남은 조각만 받는다. 나머지는 `collect`와 같다.

    저장을 마친 조각은 다시 받지 않고, 받다가 끊긴 조각은 처음부터 받는다. 이미 끝난 수집이면
    아무것도 받지 않는다. 그런 번호의 수집이 없으면 `ValueError`, 지금 다른 곳에서 돌고 있는
    수집이면 `RunInUseError`, 그때와 똑같이 나눌 수 없는 수집이면 `ResumeError`를 낸다.
    """
    store = DataStore() if store is None else store
    record = store.run(run_id)
    if record is None:
        raise ValueError("그런 번호의 수집이 없습니다. automaticrest run show 명령으로 보세요.")
    with store.running(run_id):
        done = store.finished_pieces(run_id)
        if len(done) == record.piece_count:
            return RunResult(run_id, Loaded())
        plan = _same_plan(record, done)
        key = _usable_key(plan, keys)
        return _fetch(plan, run_id, done, store, limiter, key, audit, on_piece)


def _same_plan(record: RunRecord, done: dict[int, dict[str, object]]) -> Plan:
    """기록에 남은 조건으로 계획을 다시 만들고, 끝난 조각이 그때와 같은지 확인한다."""
    found = CATALOG.get(record.dataset)
    if found is not None:
        plan = found.plan(record.conditions)
        if len(plan.pieces) == record.piece_count and all(
            json.loads(json.dumps(dict(plan.pieces[number - 1].conditions))) == conditions
            for number, conditions in done.items()
        ):
            return plan
    raise ResumeError(
        f"{record.dataset} 수집을 그때와 똑같이 나눌 수 없어 이어받지 못합니다. "
        "같은 조건으로 처음부터 다시 모으세요."
    )


def _usable_key(plan: Plan, keys: KeyStore | None) -> str:
    """수집에 쓸 API 키를 찾는다. 조건에 키가 들어 있으면 `ValueError`를 낸다."""
    key = (KeyStore() if keys is None else keys).require(plan.dataset.connection)
    conditions = dict(plan.conditions)
    if mask_secret_in_rows([conditions], key) != [conditions]:
        raise ValueError("조건에 API 키가 들어 있습니다. 키는 automaticrest key set으로 넣으세요.")
    return key


def _fetch(
    plan: Plan,
    run_id: str,
    done: Container[int],
    store: DataStore,
    limiter: RateLimiter | None,
    key: str,
    audit: AuditLog | None,
    on_piece: Callable[[Progress], None] | None,
) -> RunResult:
    """`done`에 없는 조각을 차례로 받아 저장한다."""
    limiter = RateLimiter(0.0) if limiter is None else limiter
    total = Loaded()
    for piece_no, piece in enumerate(plan.pieces, start=1):
        if piece_no in done:
            continue
        ref = PieceRef(plan.dataset.name, run_id, piece_no)
        send = Outbound(plan.dataset.connection, piece=ref, audit=audit)
        collected_at = datetime.now(timezone.utc)
        received = piece.fetch(send, limiter, key)
        loaded = store.load_piece(
            plan.dataset, run_id, piece_no, piece.conditions, received, collected_at=collected_at
        )
        total += loaded
        if on_piece is not None:
            on_piece(Progress(run_id, piece_no, len(plan.pieces), loaded))
    return RunResult(run_id, total)
