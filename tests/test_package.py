"""설치된 패키지의 기본 정보 테스트."""

from __future__ import annotations

from importlib import metadata

import automaticrest


def test_version_matches_installed_metadata() -> None:
    """코드에 적힌 버전과 설치 정보의 버전이 같다."""
    assert automaticrest.__version__ == metadata.version("automaticrest")
