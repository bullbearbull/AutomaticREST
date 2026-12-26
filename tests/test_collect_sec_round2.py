"""미국 SEC 프리셋의 추가 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Mapping

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.sec import BASE_URL, SecClient

CONTACT = "someone.long+data@example.com"
CIK = "0000320193"
ACCESSION = "0000320193-23-000106"
NO_DATA = b"<?xml version='1.0'?><Error><Code>NoSuchKey</Code><Message>none</Message></Error>"


class _Server:
    """경로마다 정해 둔 응답을 돌려주는 전송. 없는 경로는 데이터가 없다는 404다."""

    def __init__(self, answers: Mapping[str, object]) -> None:
        self._answers = answers
        self.paths: list[str] = []

    def __call__(self, url: str, timeout: float, headers: Mapping[str, str]) -> tuple[int, bytes]:
        path = url.removeprefix(BASE_URL)
        self.paths.append(path)
        if path not in self._answers:
            return 404, NO_DATA
        answer = self._answers[path]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return 200, body


def _client(server: _Server) -> SecClient:
    return SecClient(CONTACT, transport=server, limiter=RateLimiter(0.0))


def test_xbrl_files_returns_empty_dict_when_index_is_missing() -> None:
    """index.json이 없다는 404(NoSuchKey) 응답은 빈 사전이어야 한다."""
    server = _Server({})
    assert _client(server).xbrl_files(CIK, ACCESSION) == {}
