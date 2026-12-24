"""수집 실행 — 조각을 차례로 받아 저장소에 넘긴다."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from automaticrest.audit import PieceRef
from automaticrest.collect.client import RateLimiter
from automaticrest.datasets import Plan
from automaticrest.load import DataStore, Loaded
from automaticrest.outbound import Outbound


@dataclass(frozen=True)
class RunResult:
    """수집 하나의 번호와 저장한 결과."""

    run_id: str
    loaded: Loaded


def collect(
    plan: Plan, *, store: DataStore | None = None, limiter: RateLimiter | None = None
) -> RunResult:
    """수집 계획의 조각을 차례로 받아 저장한다. 요청은 켠 연결로만 나간다.

    조각마다 받은 행을 한 번에 저장하므로, 도중에 오류가 나면 그 전까지 끝난 조각만 남는다.
    같은 수집을 다시 실행하면 처음부터 받지만, 이미 있는 행이 두 번 들어가지는 않는다.
    """
    store = DataStore() if store is None else store
    limiter = RateLimiter() if limiter is None else limiter
    run_id = f"run_{secrets.token_hex(16)}"
    store.start_run(plan.dataset, run_id, plan.conditions, len(plan.pieces))
    loaded = Loaded()
    for piece_no, piece in enumerate(plan.pieces, start=1):
        ref = PieceRef(plan.dataset.name, run_id, piece_no)
        received = piece.fetch(Outbound(plan.dataset.connection, piece=ref), limiter)
        loaded += store.load_piece(plan.dataset, run_id, piece_no, piece.conditions, received)
    return RunResult(run_id, loaded)
