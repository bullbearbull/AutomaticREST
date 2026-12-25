"""공개 자료 원본 저장 테스트 — 완료된 쌍만 보이고, 끊긴 저장은 다시 쓴다."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from datetime import date
from pathlib import Path

import pytest

from automaticrest import filings
from automaticrest.collect.client import CollectError
from automaticrest.files import lock_file
from automaticrest.filings import Filing, FilingStore, pack


def _filing() -> Filing:
    return Filing(
        source="opendart",
        filing_id="20260320000045",
        company_id="00126380",
        company_name="가상 회사",
        report="사업 보고서",
        amended=False,
        period_end=date(2025, 12, 31),
        filed_at=date(2026, 3, 20),
        source_urls=("https://example.com/filing",),
    )


def _paths(store: FilingStore, filing: Filing) -> tuple[Path, Path]:
    folder = store.folder / filing.source / filing.company_id
    return folder / f"{filing.filing_id}.json", folder / f"{filing.filing_id}.zip"


def test_filing_is_frozen() -> None:
    filing = _filing()
    with pytest.raises(FrozenInstanceError):
        filing.report = "다른 보고서"  # type: ignore[misc]


def test_pack_is_deterministic_and_checks_names() -> None:
    files = {"b.txt": b"second", "a.txt": b"first"}
    assert pack(files) == pack(dict(reversed(list(files.items()))))
    assert pack(files) == pack(files)
    with zipfile.ZipFile(io.BytesIO(pack(files))) as archive:
        assert archive.namelist() == ["a.txt", "b.txt"]
        assert archive.read("a.txt") == b"first"

    for name in ("", "..", ".hidden", "a/b", "a b", "한글"):
        with pytest.raises(ValueError):
            pack({name: b"x"})


def test_save_writes_json_first_and_never_changes_a_complete_pair(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    data = pack({"a.txt": b"first"})
    json_path, zip_path = _paths(store, filing)

    assert not store.has(filing.source, filing.company_id, filing.filing_id)
    assert store.save(filing, data)
    assert store.has(filing.source, filing.company_id, filing.filing_id)
    assert zip_path.read_bytes() == data

    metadata = json.loads(json_path.read_text(encoding="utf-8"))
    assert metadata == {
        "format": 1,
        "source": filing.source,
        "filing_id": filing.filing_id,
        "company_id": filing.company_id,
        "company_name": filing.company_name,
        "report": filing.report,
        "amended": filing.amended,
        "period_end": "2025-12-31",
        "filed_at": "2026-03-20",
        "received_at": metadata["received_at"],
        "source_urls": ["https://example.com/filing"],
        "zip_bytes": len(data),
        "zip_sha256": hashlib.sha256(data).hexdigest(),
    }
    assert metadata["received_at"].endswith("Z")

    before_json = json_path.read_bytes()
    before_zip = zip_path.read_bytes()
    assert not store.save(filing, pack({"a.txt": b"changed"}))
    assert json_path.read_bytes() == before_json
    assert zip_path.read_bytes() == before_zip


def test_json_without_zip_is_replaced_on_the_next_save(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    json_path, zip_path = _paths(store, filing)
    json_path.parent.mkdir(parents=True)
    json_path.write_text("끊긴 저장", encoding="utf-8")

    assert not store.has(filing.source, filing.company_id, filing.filing_id)
    assert store.save(filing, pack({"a.txt": b"first"}))
    assert json.loads(json_path.read_text(encoding="utf-8"))["format"] == 1
    assert zip_path.is_file()


def test_a_save_can_break_between_json_and_zip_and_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    data = pack({"a.txt": b"first"})
    json_path, zip_path = _paths(store, filing)
    real_replace = filings._replace  # type: ignore[attr-defined]
    calls = 0

    def fail_second(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("디스크 오류")
        real_replace(source, target)

    monkeypatch.setattr(filings, "_replace", fail_second)
    with pytest.raises(CollectError, match="저장하지 못했습니다"):
        store.save(filing, data)

    assert json_path.is_file()
    assert not zip_path.exists()
    assert not list(json_path.parent.glob(".*.tmp"))

    monkeypatch.setattr(filings, "_replace", real_replace)
    assert store.save(filing, data)
    assert zip_path.read_bytes() == data


def test_two_saves_of_one_filing_cannot_both_replace_the_zip(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    data = pack({"a.txt": b"first"})
    barrier = threading.Barrier(2)

    def save() -> bool:
        barrier.wait(timeout=5)
        return store.save(filing, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: save(), range(2)))

    assert sorted(results) == [False, True]
    assert _paths(store, filing)[1].read_bytes() == data


def test_two_programs_saving_one_filing_keep_one_matching_pair(tmp_path: Path) -> None:
    # 먼저 끝난 쪽의 JSON과 ZIP이 함께 남아야 한다. 섞이면 JSON의 해시가 ZIP과 어긋난다.
    code = """
import sys, time
from pathlib import Path
from automaticrest.filings import Filing, FilingStore, pack

folder, who = Path(sys.argv[1]), sys.argv[2]
store = FilingStore(folder / "filings")
data = pack({"a.txt": who.encode() * 1000})
(folder / f"ready-{who}").touch()
while len(list(folder.glob("ready-*"))) < 2:
    time.sleep(0.001)
for number in range(40):
    filing = Filing("opendart", f"2026{number:010d}", "00126380", who, "사업보고서", False,
                    "2025-12-31", "2026-03-20", ())
    print(int(store.save(filing, data)), end="")
"""
    programs = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path), who], stdout=subprocess.PIPE, text=True
        )
        for who in ("a", "b")
    ]
    saved = [program.communicate(timeout=60)[0] for program in programs]

    assert [program.returncode for program in programs] == [0, 0]
    folder = tmp_path / "filings" / "opendart" / "00126380"
    for number, answers in enumerate(zip(*saved, strict=True)):
        metadata = json.loads((folder / f"2026{number:010d}.json").read_text(encoding="utf-8"))
        data = (folder / f"2026{number:010d}.zip").read_bytes()
        assert sorted(answers) == ["0", "1"]
        assert metadata["company_name"] == "ab"[answers.index("1")]
        assert metadata["zip_sha256"] == hashlib.sha256(data).hexdigest()


def test_a_save_stops_when_another_program_keeps_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilingStore(tmp_path / "filings")
    filing = _filing()
    monkeypatch.setattr(filings, "_LOCK_TIMEOUT", 0.0)
    store.folder.mkdir()
    lock = lock_file(store.folder / ".lock", 0.0)
    assert lock is not None
    with closing(lock), pytest.raises(CollectError, match="다른 곳에서"):
        store.save(filing, pack({"a.txt": b"first"}))

    assert not store.has(filing.source, filing.company_id, filing.filing_id)
    assert store.save(filing, pack({"a.txt": b"first"}))


@pytest.mark.parametrize(
    "filing",
    [
        replace(_filing(), source="other"),
        replace(_filing(), company_id="123"),
        replace(_filing(), filing_id="bad"),
        replace(_filing(), period_end="2026-02-30"),
        replace(_filing(), filed_at="2026-13-01"),
        replace(_filing(), source_urls=("http://example.com/filing",)),
        replace(_filing(), source_urls=("https://user@example.com/filing",)),
        replace(_filing(), source_urls=("https://example.com/filing?api_key=",)),
        replace(_filing(), source_urls=("https://example.com/filing?CRTFC_KEY=1",)),
    ],
)
def test_invalid_filing_values_write_nothing(tmp_path: Path, filing: Filing) -> None:
    store = FilingStore(tmp_path / "filings")
    with pytest.raises(ValueError):
        store.save(filing, pack({"a.txt": b"first"}))
    assert not store.folder.exists()


def test_invalid_zip_writes_nothing(tmp_path: Path) -> None:
    store = FilingStore(tmp_path / "filings")
    with pytest.raises(ValueError):
        store.save(_filing(), b"not a zip")
    assert not store.folder.exists()
