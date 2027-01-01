"""공개 자료의 원본 ZIP과 설명을 한 쌍으로 안전하게 저장한다."""

from __future__ import annotations

import hashlib
import io
import json
import lzma
import os
import re
import sqlite3
import tempfile
import zipfile
import zlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from automaticrest.collect.client import SECRET_PARAM_NAMES, CollectError
from automaticrest.files import _replace, lock_file

_SOURCES = {
    "opendart": (8, re.compile(r"[0-9]{14}\Z")),
    "sec": (10, re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}\Z")),
}
_PACK_NAME = re.compile(r"[A-Za-z0-9._-]+\Z")
#: 주소에 남으면 안 되는 키 파라미터 이름. 대소문자를 가리지 않고 견준다.
_SECRET_NAMES = frozenset(name.lower() for name in SECRET_PARAM_NAMES)
#: 다른 곳에서 저장하는 동안 기다리는 시간(초).
_LOCK_TIMEOUT = 30.0


@dataclass(frozen=True)
class Filing:
    """호출자가 아는 공개 자료 정보."""

    source: str
    filing_id: str
    company_id: str
    company_name: str
    report: str
    amended: bool
    period_end: date | str
    filed_at: date | str
    source_urls: Sequence[str]


def _identifiers(source: str, company_id: str, filing_id: str) -> None:
    rule = _SOURCES.get(source)
    if rule is None:
        raise ValueError("출처가 올바르지 않습니다.")
    company_length, filing_pattern = rule
    if not isinstance(company_id, str) or re.fullmatch(r"[0-9]+", company_id) is None:
        raise ValueError("회사 번호가 올바르지 않습니다.")
    if len(company_id) != company_length:
        raise ValueError("회사 번호가 올바르지 않습니다.")
    if not isinstance(filing_id, str) or filing_pattern.fullmatch(filing_id) is None:
        raise ValueError("공개 번호가 올바르지 않습니다.")


def _date(value: date | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError("날짜가 올바르지 않습니다.") from None
        if parsed.isoformat() == value:
            return parsed
    raise ValueError("날짜가 올바르지 않습니다.")


def _url(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("주소가 올바르지 않습니다.")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("주소가 올바르지 않습니다.")
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        raise ValueError("주소가 올바르지 않습니다.") from None
    if parts.scheme.lower() != "https" or not hostname:
        raise ValueError("주소가 올바르지 않습니다.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("주소가 올바르지 않습니다.")
    # 키는 조각, 조각 안의 물음표 뒤, 경로나 쿼리의 세미콜론 뒤에 붙어도 주소에 남으면 안 된다.
    tail = f"{parts.path.partition(';')[2]}&{parts.query}&{parts.fragment}"
    params = parse_qsl(tail.replace(";", "&").replace("?", "&"), keep_blank_values=True)
    if any(name.lower() in _SECRET_NAMES for name, _ in params):
        raise ValueError("주소가 올바르지 않습니다.")
    return value


def _filing_values(filing: Filing) -> tuple[date, date, list[str]]:
    if not isinstance(filing.company_name, str) or not isinstance(filing.report, str):
        raise ValueError("공개 자료 정보가 올바르지 않습니다.")
    if not isinstance(filing.amended, bool):
        raise ValueError("공개 자료 정보가 올바르지 않습니다.")
    if isinstance(filing.source_urls, (str, bytes)) or not isinstance(filing.source_urls, Sequence):
        raise ValueError("주소가 올바르지 않습니다.")
    return (
        _date(filing.period_end),
        _date(filing.filed_at),
        [_url(value) for value in filing.source_urls],
    )


def _zip_bytes(value: bytes) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError("ZIP 파일이 올바르지 않습니다.")
    data = bytes(value)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            bad_member = archive.testzip()
            infos = archive.infolist()
            first = min(
                (info.header_offset for info in infos),
                default=archive.start_dir,
            )
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        EOFError,
        RuntimeError,
        NotImplementedError,
        zlib.error,
        lzma.LZMAError,
        # 깨진 bzip2 압축은 OSError를 낸다. 읽는 대상이 메모리라 파일 오류는 아니다.
        OSError,
    ):
        raise ValueError("ZIP 파일이 올바르지 않습니다.") from None
    # 잘린 ZIP 안쪽의 끝 기록을 찾아 통과할 수 있으므로 첫 항목이 맨 앞에서 시작해야 한다.
    if bad_member is not None or first != 0:
        raise ValueError("ZIP 파일이 올바르지 않습니다.")
    # 문서가 없으면 완료된 자료가 아니고, 이름이 겹치면 풀 때 앞 문서가 사라진다.
    names = [info.filename for info in infos]
    if not any(not info.is_dir() for info in infos) or len(set(names)) != len(names):
        raise ValueError("ZIP 파일이 올바르지 않습니다.")
    return data


def _write_bytes(path: Path, data: bytes) -> None:
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _complete_pair(
    json_path: Path, zip_path: Path, source: str, company_id: str, filing_id: str
) -> bool:
    """JSON과 ZIP이 서로 맞는 완료된 쌍인지 본다. 잘리거나 바뀐 파일은 완료로 보지 않는다."""
    try:
        metadata = json.loads(json_path.read_text(encoding="utf-8-sig"))
        if not isinstance(metadata, dict):
            return False
        if (
            metadata.get("format") != 1
            or metadata.get("source") != source
            or metadata.get("company_id") != company_id
            or metadata.get("filing_id") != filing_id
            or type(metadata.get("zip_bytes")) is not int
            or not isinstance(metadata.get("zip_sha256"), str)
            or zip_path.stat().st_size != metadata["zip_bytes"]
        ):
            return False
        digest = hashlib.sha256()
        with zip_path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        return bool(digest.hexdigest() == metadata["zip_sha256"].lower())
    except (OSError, ValueError):
        return False


class FilingStore:
    """한 공개 자료를 ZIP과 JSON 한 쌍으로 저장한다.

    저장은 한 번에 하나씩 한다. 여러 프로세스가 같은 폴더에 함께 저장해도 먼저 끝난 쌍이 남고,
    나중에 온 쪽은 아무것도 바꾸지 않는다. 폴더의 `.lock`은 이 순서를 지키려고 잠그는 빈 파일이다.
    """

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)

    def _paths(self, source: str, company_id: str, filing_id: str) -> tuple[Path, Path]:
        _identifiers(source, company_id, filing_id)
        folder = self.folder / source / company_id
        return folder / f"{filing_id}.json", folder / f"{filing_id}.zip"

    def has(self, source: str, company_id: str, filing_id: str) -> bool:
        """서로 맞는 JSON과 ZIP이 있을 때만 완료된 자료로 본다."""
        json_path, zip_path = self._paths(source, company_id, filing_id)
        return _complete_pair(json_path, zip_path, source, company_id, filing_id)

    @contextmanager
    def _saving(self) -> Iterator[None]:
        """저장하는 동안 폴더를 잠근다. 프로그램이 갑자기 끝나도 운영체제가 잠금을 푼다."""
        # 잠금 파일은 지우지 않는다. 지우면 기다리던 쪽과 새로 온 쪽이 다른 파일을 잠글 수 있다.
        path = self.folder / ".lock"
        self.folder.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        lock = lock_file(path, _LOCK_TIMEOUT)
        if lock is None:
            raise CollectError(
                "다른 곳에서 같은 폴더에 저장하고 있어 파일을 저장하지 못했습니다. "
                "그쪽이 끝난 뒤에 다시 하세요."
            )
        with closing(lock):
            yield

    def save(self, filing: Filing, zip_data: bytes) -> bool:
        """완료된 쌍이 없으면 JSON을 먼저 쓰고 ZIP을 마지막에 쓴다. 이미 있으면 `False`다."""
        json_path, zip_path = self._paths(filing.source, filing.company_id, filing.filing_id)
        if _complete_pair(json_path, zip_path, filing.source, filing.company_id, filing.filing_id):
            return False
        period_end, filed_at, source_urls = _filing_values(filing)
        data = _zip_bytes(zip_data)
        received_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        received_at = received_at.replace("+00:00", "Z")
        metadata = {
            "format": 1,
            "source": filing.source,
            "filing_id": filing.filing_id,
            "company_id": filing.company_id,
            "company_name": filing.company_name,
            "report": filing.report,
            "amended": filing.amended,
            "period_end": period_end.isoformat(),
            "filed_at": filed_at.isoformat(),
            "received_at": received_at,
            "source_urls": source_urls,
            "zip_bytes": len(data),
            "zip_sha256": hashlib.sha256(data).hexdigest(),
        }
        json_data = json.dumps(
            metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        try:
            with self._saving():
                # 기다리는 동안 다른 곳에서 저장을 끝냈을 수 있다.
                if _complete_pair(
                    json_path, zip_path, filing.source, filing.company_id, filing.filing_id
                ):
                    return False
                json_path.parent.mkdir(parents=True, exist_ok=True)
                _write_bytes(json_path, json_data)
                _write_bytes(zip_path, data)
        except (OSError, sqlite3.Error) as exc:
            raise CollectError("파일을 저장하지 못했습니다.") from exc
        return True


def _pack_name(name: str) -> None:
    if not isinstance(name, str) or _PACK_NAME.fullmatch(name) is None or name.startswith("."):
        raise ValueError("ZIP 안의 이름이 올바르지 않습니다.")


def pack(files: Mapping[str, bytes]) -> bytes:
    """같은 파일을 항상 같은 바이트의 ZIP으로 만든다."""
    for name, data in files.items():
        _pack_name(name)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError("ZIP 안의 내용이 올바르지 않습니다.")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o600 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, bytes(files[name]))
    return buffer.getvalue()


__all__ = ["Filing", "FilingStore", "pack"]
