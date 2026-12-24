"""설정 폴더의 위치."""

from __future__ import annotations

import os
import sys
from pathlib import Path

HOME_ENV_VAR = "AUTOMATICREST_HOME"
_APP_NAME = "automaticrest"


def home_dir() -> Path:
    """설정과 데이터를 두는 폴더. `AUTOMATICREST_HOME` 환경 변수로 바꿀 수 있다."""
    override = (os.environ.get(HOME_ENV_VAR) or "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    return base / _APP_NAME


def config_dir() -> Path:
    """설정 파일을 두는 폴더."""
    return home_dir() / "config"


def data_dir() -> Path:
    """받은 데이터를 두는 폴더."""
    return home_dir() / "data"


def audit_dir() -> Path:
    """감사 로그를 두는 폴더."""
    return home_dir() / "audit"
