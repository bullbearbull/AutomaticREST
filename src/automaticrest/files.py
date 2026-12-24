"""내 계정만 읽고 쓰는 파일을 한 번에 바꿔 넣는 함수."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

#: 파일을 바꿔 넣지 못했을 때 다시 해 보기 전에 기다리는 시간(초).
_REPLACE_DELAYS = (0.05, 0.1, 0.2, 0.4)


def write_private(path: Path, text: str) -> None:
    """내 계정만 읽는 임시 파일에 다 쓴 뒤 한 번에 바꿔 넣는다. 폴더는 있어야 한다."""
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _replace(source: Path, target: Path) -> None:
    """파일을 바꿔 넣는다. 다른 프로그램이 잠깐 열고 있으면 조금 기다렸다 다시 한다."""
    for delay in _REPLACE_DELAYS:
        try:
            os.replace(source, target)
        except PermissionError:
            time.sleep(delay)
        else:
            return
    os.replace(source, target)
