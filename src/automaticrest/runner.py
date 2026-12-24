"""수집 실행 — 조각을 차례로 받아 저장소에 넘긴다."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass

from automaticrest.audit import AuditLog, PieceRef
from automaticrest.collect.client import RateLimiter, mask_secret_in_rows
from automaticrest.datasets import Plan
from automaticrest.keys import KeyStore
from automaticrest.load import DataStore, Loaded
from automaticrest.outbound import Outbound


@dataclass(frozen=True)
class RunResult:
    """수집 하나의 번호와 저장한 결과."""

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
    on_piece: Callable[[Progress], None] | None = None,
) -> RunResult:
    """수집 계획의 조각을 차례로 받아 저장한다. 요청은 켠 연결로만 나간다.

    API 키는 환경 변수, 보관한 키의 차례로 찾고, 없으면 시작하기 전에 `MissingApiKeyError`를
    낸다. 조각마다 받은 행을 한 번에 저장하므로, 도중에 오류가 나면 그 전까지 끝난 조각만
    남는다. 같은 수집을 다시 실행하면 처음부터 받지만, 이미 있는 행이 두 번 들어가지는 않는다.
    조각을 저장할 때마다 `on_piece`를 부른다.
    """
    store = DataStore() if store is None else store
    limiter = RateLimiter() if limiter is None else limiter
    key = (KeyStore() if keys is None else keys).require(plan.dataset.connection)
    conditions = dict(plan.conditions)
    if mask_secret_in_rows([conditions], key) != [conditions]:
        raise ValueError("조건에 API 키가 들어 있습니다. 키는 automaticrest key set으로 넣으세요.")
    run_id = f"run_{secrets.token_hex(16)}"
    store.start_run(plan.dataset, run_id, plan.conditions, len(plan.pieces))
    total = Loaded()
    for piece_no, piece in enumerate(plan.pieces, start=1):
        ref = PieceRef(plan.dataset.name, run_id, piece_no)
        send = Outbound(plan.dataset.connection, piece=ref, audit=audit)
        received = piece.fetch(send, limiter, key)
        loaded = store.load_piece(plan.dataset, run_id, piece_no, piece.conditions, received)
        total += loaded
        if on_piece is not None:
            on_piece(Progress(run_id, piece_no, len(plan.pieces), loaded))
    return RunResult(run_id, total)
