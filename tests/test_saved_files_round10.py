"""한도와 저장 파일의 경계 상황 회귀 테스트 — 지어낸 이름과 수만 쓴다."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from automaticrest.connections import Limits
from automaticrest.filings import Filing, FilingStore, pack
from automaticrest.limits import RequestCounter, RequestLimitReached
from tests.conftest import FakeTime


def _filing() -> Filing:
    return Filing(
        source="opendart",
        filing_id="20260320000045",
        company_id="00126380",
        company_name="가상 회사",
        report="사업 보고서",
        amended=False,
        period_end="2025-12-31",
        filed_at="2026-03-20",
        source_urls=("https://example.com/filing",),
    )


@pytest.mark.parametrize(
    "mode",
    ["cut-zip", "zip-only", "json-and-cut-zip", "broken-json", "changed-zip"],
)
def test_an_incomplete_saved_pair_is_saved_again(tmp_path: Path, mode: str) -> None:
    """ZIP이나 JSON이 잘렸거나 없으면 완료된 자료로 보지 않고 다시 저장한다."""
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    folder = store.folder / filing.source / filing.company_id
    folder.mkdir(parents=True)
    json_path = folder / f"{filing.filing_id}.json"
    zip_path = folder / f"{filing.filing_id}.zip"
    old_data = pack({"a.txt": b"old filing"})
    new_data = pack({"a.txt": b"new filing"})

    if mode == "cut-zip":
        zip_path.write_bytes(old_data[: len(old_data) // 2])
    elif mode == "zip-only":
        zip_path.write_bytes(old_data)
    else:
        metadata = {
            "format": 1,
            "source": filing.source,
            "filing_id": filing.filing_id,
            "company_id": filing.company_id,
            "company_name": filing.company_name,
            "report": filing.report,
            "amended": False,
            "period_end": "2025-12-31",
            "filed_at": "2026-03-20",
            "received_at": "2026-03-20T00:00:00Z",
            "source_urls": ["https://example.com/filing"],
            "zip_bytes": len(old_data),
            "zip_sha256": hashlib.sha256(old_data).hexdigest(),
        }
        json_path.write_text(json.dumps(metadata), encoding="utf-8")
        if mode == "json-and-cut-zip":
            zip_path.write_bytes(old_data[: len(old_data) // 2])
        elif mode == "broken-json":
            json_path.write_text('{"format": 1', encoding="utf-8")
            zip_path.write_bytes(old_data)
        else:
            changed = bytearray(old_data)
            changed[len(changed) // 2] ^= 0xFF
            zip_path.write_bytes(bytes(changed))

    assert not store.has(filing.source, filing.company_id, filing.filing_id)
    assert store.save(filing, new_data)
    assert store.has(filing.source, filing.company_id, filing.filing_id)
    assert zip_path.read_bytes() == new_data
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    assert saved["zip_sha256"] == hashlib.sha256(new_data).hexdigest()


def test_an_expired_pause_does_not_return_when_the_clock_goes_back(
    fake_time: FakeTime,
) -> None:
    """끝난 멈춤을 본 뒤에는 시계를 뒤로 돌려도 그 멈춤이 되살아나지 않는다."""
    fake_time.now = float(int(fake_time.now))
    RequestCounter().pause("sample", 600)
    fake_time.now += 601
    RequestCounter().take("sample", Limits(), "보기")

    fake_time.now -= 1200
    RequestCounter().take("sample", Limits(), "보기")
    assert fake_time.slept == []


def test_waiting_for_a_limit_does_not_start_over(fake_time: FakeTime) -> None:
    """기다리는 동안 멈춤이 더해져도 한 번의 요청이 60초 넘게 기다리지는 않는다."""
    fake_time.now = float(int(fake_time.now))
    started = fake_time.now
    limits = Limits(hour=1)
    RequestCounter().take("sample", limits, "보기")
    fake_time.now += 60 * 60 - 60
    real_sleep = fake_time.sleep
    paused = False

    def sleep_then_pause(seconds: float) -> None:
        nonlocal paused
        real_sleep(seconds)
        if not paused:
            paused = True
            RequestCounter().pause("sample", 60)

    fake_time.sleep = sleep_then_pause  # type: ignore[method-assign]
    with pytest.raises(RequestLimitReached) as info:
        RequestCounter().take("sample", limits, "보기")

    assert fake_time.slept == [60]
    assert info.value.retry_at is not None
    assert info.value.retry_at.timestamp() == started + 60 * 60 + 60
