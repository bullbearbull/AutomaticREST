"""일본 EDINET 프리셋 7차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.edinet import EdinetClient, collect_edinet

KEY = "0123456789abcdef0123456789abcdef"
DAY = "2024-06-25"
DOC = "S100ABCD"

EMPTY_LIST = json.dumps({"metadata": {"status": "200", "message": "OK"}, "results": []}).encode()
NOT_FOUND = json.dumps(
    {
        "metadata": {
            "title": "提出された書類を取得するためのAPI",
            "status": "404",
            "message": "Not Found",
        }
    }
).encode()


class _Server:
    """받은 주소를 적어 두고 빈 서류 목록이나 없는 서류로 답한다."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        return 200, NOT_FOUND if "/documents/" in url else EMPTY_LIST


def _client(server: _Server) -> EdinetClient:
    return EdinetClient(KEY, transport=server, limiter=RateLimiter(0.0))


@pytest.mark.parametrize(
    "given",
    [
        {"doc_types": 120},
        {"doc_types": [120]},
        {"doc_types": ["120", 160]},
        {"edinet_codes": 2144},
        {"edinet_codes": [2144]},
    ],
)
def test_document_filters_that_are_not_text_are_refused(given: dict[str, Any]) -> None:
    """서류를 고르는 값에 글이 아닌 값이 오면 요청을 보내기 전에 ValueError다."""
    server = _Server()
    with pytest.raises(ValueError):
        _client(server).documents(DAY, **given)
    assert server.urls == []


@pytest.mark.parametrize("elements", [123, [123], ["a:Sales", 1]])
def test_element_filters_that_are_not_text_are_refused(elements: Any) -> None:
    """항목을 고르는 값에 글이 아닌 값이 오면 요청을 보내기 전에 ValueError다."""
    server = _Server()
    with pytest.raises(ValueError):
        _client(server).values(DOC, elements)
    assert server.urls == []


@pytest.mark.parametrize("given", [{"doc_types": 120}, {"edinet_codes": [2144]}])
def test_collect_refuses_filters_that_are_not_text(tmp_path: Path, given: dict[str, Any]) -> None:
    """모아 받기에서도 글이 아닌 고름값은 요청을 보내기 전에 ValueError다."""
    server = _Server()
    with pytest.raises(ValueError):
        collect_edinet(
            tmp_path,
            DAY,
            api_key=KEY,
            transport=server,
            limiter=RateLimiter(0.0),
            **given,
        )
    assert server.urls == []
    assert list(tmp_path.iterdir()) == []
