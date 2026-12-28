"""공개 자료 원본 저장의 압축 손상과 잘린 ZIP 회귀 테스트."""

from __future__ import annotations

import io
import struct
import zipfile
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


def _damaged_zip(compression: int) -> bytes:
    """압축한 항목의 압축 데이터 가운데 한 바이트를 바꾼 ZIP."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("report.txt", b"original filing " * 200)
    data = bytearray(buffer.getvalue())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.infolist()[0]
    name_length, extra_length = struct.unpack_from("<HH", data, info.header_offset + 26)
    start = info.header_offset + 30 + name_length + extra_length
    data[start + info.compress_size // 2] ^= 0xFF
    return bytes(data)


@pytest.mark.parametrize(
    "compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA], ids=["bzip2", "lzma"]
)
def test_save_rejects_a_zip_whose_compressed_member_is_damaged(
    tmp_path: Path, compression: int
) -> None:
    store = FilingStore(tmp_path / "filings")

    with pytest.raises(ValueError, match="ZIP"):
        store.save(_filing(), _damaged_zip(compression))

    assert not store.folder.exists()


def test_save_rejects_a_cut_off_zip_whose_inner_zip_looks_whole(tmp_path: Path) -> None:
    inner = pack({"a.txt": b"inner filing"})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("inner.zip", inner)
        archive.writestr("later.txt", b"later filing")
    outer = buffer.getvalue()
    cut = outer.index(inner) + len(inner)
    store = FilingStore(tmp_path / "filings")

    with pytest.raises(ValueError, match="ZIP"):
        store.save(_filing(), outer[:cut])

    assert not store.folder.exists()
