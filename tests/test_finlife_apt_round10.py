"""금융상품·아파트 실거래 프리셋 10라운드 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.apt_trade import apt_trades, collect_apt_trades
from automaticrest.collect.presets.finlife import FinlifeClient

TEST_KEY = "made-up-key-1234567890"


class QueueTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        if not self.responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self.responses.pop(0)


def _finlife_page(
    base: list[dict[str, Any]], options: list[dict[str, Any]], max_page: int
) -> tuple[int, bytes]:
    result = {
        "err_cd": "000",
        "err_msg": "정상",
        "now_page_no": 1,
        "max_page_no": max_page,
        "baseList": base,
        "optionList": options,
    }
    return 200, json.dumps({"result": result}, ensure_ascii=False).encode("utf-8")


def _finlife(transport: QueueTransport) -> FinlifeClient:
    return FinlifeClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def test_a_bad_lawd_cd_is_reported_before_a_missing_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """키가 없어도 잘못 쓴 법정동코드를 먼저 알려 주고 요청은 보내지 않는다."""
    monkeypatch.delenv("AUTOMATICREST_DATA_GO_KR_API_KEY", raising=False)
    transport = QueueTransport([])
    with pytest.raises(ValueError, match="LAWD_CD"):
        apt_trades("1111", "202411", transport=transport, limiter=RateLimiter(0.0))
    with pytest.raises(ValueError, match="LAWD_CD"):
        collect_apt_trades(
            tmp_path / "out",
            lawd_cd="1111",
            deal_ymds="202411",
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
    assert not (tmp_path / "out").exists()


def test_rows_with_a_zero_page_count_are_an_error() -> None:
    """전체 쪽 수가 0인데 상품·옵션 행이 오면 모순된 응답으로 거절한다."""
    page = _finlife_page(
        [{"fin_prdt_cd": "AA0001", "fin_prdt_nm": "가상 예금"}],
        [{"fin_prdt_cd": "AA0001", "save_trm": "12"}],
        0,
    )
    transport = QueueTransport([page])
    with pytest.raises(ApiError) as caught:
        _finlife(transport).search("depositProductsSearch", "020000")
    assert caught.value.code == "invalid-response"
    assert len(transport.urls) == 1


def test_collect_apt_trades_refuses_a_mapping_of_months(tmp_path: Path) -> None:
    """계약년월을 사전으로 주면 키만 몰래 쓰지 말고 보내기 전에 거절한다."""
    transport = QueueTransport([])
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="DEAL_YMD"):
        collect_apt_trades(
            out_dir,
            lawd_cd="11110",
            deal_ymds={"202411": "가상 메모"},  # type: ignore[arg-type]
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
    assert not out_dir.exists()
