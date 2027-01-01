"""공개 자료 원본 저장의 빈 ZIP, 겹친 이름, 주소 속 키 회귀 테스트."""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from automaticrest.filings import Filing, FilingStore, pack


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


def _zip(members: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "data",
    [_zip([]), _zip([("folder/", b"")])],
    ids=["empty", "folder-only"],
)
def test_save_rejects_a_zip_without_any_document(tmp_path: Path, data: bytes) -> None:
    store = FilingStore(tmp_path / "filings")

    with pytest.raises(ValueError, match="ZIP"):
        store.save(_filing(), data)

    assert not store.folder.exists()
    assert not store.has("opendart", "00126380", "20260320000045")


def test_save_rejects_a_zip_with_a_repeated_member_name(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    data = _zip([("report.txt", b"first"), ("report.txt", b"second")])

    with pytest.raises(ValueError, match="ZIP"):
        store.save(_filing(), data)

    assert not store.folder.exists()


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/filing#api_key=invented-secret",
        "https://example.com/filing?x=1;api_key=invented-secret",
        "https://example.com/filing#/section?api_key=invented-secret",
        "https://example.com/filing;api_key=invented-secret",
    ],
    ids=["fragment", "semicolon", "fragment-query", "path-parameter"],
)
def test_save_rejects_a_key_outside_the_usual_query_place(tmp_path: Path, url: str) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = replace(_filing(), source_urls=(url,))

    with pytest.raises(ValueError, match="주소"):
        store.save(filing, pack({"a.txt": b"x"}))

    assert not store.folder.exists()
