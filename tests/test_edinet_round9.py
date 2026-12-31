"""일본 EDINET 프리셋 9차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from typing import Any

import pytest

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.edinet import EdinetClient, code_list

KEY = "0123456789abcdef0123456789abcdef"
DAY = "2024-06-25"
DOC = "S100ABCD"
VALUE_HEADER = (
    "要素ID",
    "項目名",
    "コンテキストID",
    "相対年度",
    "連結・個別",
    "期間・時点",
    "ユニットID",
    "単位",
    "値",
)


def _zip(files: list[tuple[str, bytes]]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in files:
            archive.writestr(name, content)
    return stream.getvalue()


def _tsv(element: str, value: str) -> bytes:
    stream = io.StringIO(newline="")
    row = (element, "項目", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", value)
    csv.writer(stream, delimiter="\t", quoting=csv.QUOTE_ALL).writerows([VALUE_HEADER, row])
    return stream.getvalue().encode("utf-16-le")


def _client(body: bytes) -> EdinetClient:
    return EdinetClient(KEY, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))


def _documents() -> bytes:
    row = {
        "seqNumber": 1,
        "docID": "S1000001",
        "edinetCode": "E00001",
        "docTypeCode": "120",
        "csvFlag": "1",
    }
    payload = {"metadata": {"status": "200", "message": "OK"}, "results": [row]}
    return json.dumps(payload).encode()


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf, True, "30"])
def test_a_wrong_timeout_is_refused(timeout: Any) -> None:
    """0 이하이거나 유한하지 않거나 숫자가 아닌 timeout은 보내기 전에 거절한다."""
    seen: list[float] = []

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del url
        seen.append(timeout)
        return 200, _documents()

    with pytest.raises(ValueError, match="timeout"):
        EdinetClient(KEY, transport=send, limiter=RateLimiter(0.0), timeout=timeout)
    with pytest.raises(ValueError, match="timeout"):
        code_list(transport=send, limiter=RateLimiter(0.0), timeout=timeout)
    assert seen == []


def test_files_with_the_same_name_in_a_zip_are_each_read() -> None:
    """ZIP 안에 같은 이름의 CSV가 둘이면 둘 다 한 번씩 읽는다."""
    body = _zip([("a.csv", _tsv("a:One", "1")), ("a.csv", _tsv("a:Two", "2"))])
    rows = _client(body).values(DOC)
    assert [(row["elementId"], row["value"]) for row in rows] == [("a:One", "1"), ("a:Two", "2")]


def test_filter_values_with_spaces_still_match() -> None:
    """고름값 앞뒤에 공백이 있어도 날짜·서류 번호처럼 다듬어 맞춘다."""
    client = _client(_documents())
    assert [row["seqNumber"] for row in client.documents(DAY, edinet_codes=" E00001 ")] == [1]
    assert [row["seqNumber"] for row in client.documents(DAY, doc_types=[" 120"])] == [1]
    values = _client(_zip([("a.csv", _tsv("a:Sales", "100"))]))
    assert [row["value"] for row in values.values(DOC, [" a:Sales "])] == ["100"]
