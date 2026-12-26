"""공개 자료 ZIP과 출처 주소 검사의 회귀 테스트."""

from __future__ import annotations

import io
import struct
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


def _corrupt_member(data: bytes) -> bytes:
    """중앙 디렉터리는 그대로 두고 첫 ZIP 멤버의 압축 데이터를 바꾼다."""
    damaged = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.infolist()[0]
    name_length, extra_length = struct.unpack_from("<HH", damaged, info.header_offset + 26)
    data_offset = info.header_offset + 30 + name_length + extra_length
    damaged[data_offset] ^= 0xFF
    return bytes(damaged)


def test_save_rejects_a_zip_whose_member_cannot_be_read(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    data = _corrupt_member(pack({"a.txt": b"hello world" * 100}))

    with pytest.raises(ValueError, match="ZIP"):
        store.save(_filing(), data)

    assert not store.folder.exists()


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com:bad/filing",
        "https://example.com:70000/filing",
        "https://example.com/a b",
    ],
)
def test_save_rejects_an_invalid_source_url(tmp_path: Path, url: str) -> None:
    store = FilingStore(tmp_path / "filings")

    with pytest.raises(ValueError, match="주소"):
        store.save(replace(_filing(), source_urls=(url,)), pack({"a.txt": b"x"}))

    assert not store.folder.exists()
