"""일본 EDINET 프리셋 10차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.edinet import EdinetClient, code_list

KEY = "0123456789abcdef0123456789abcdef"
DAY = "2024-06-25"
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


def _client(payload: dict[str, Any]) -> EdinetClient:
    body = json.dumps(payload).encode()
    return EdinetClient(KEY, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))


def _payload(rows: object, count: object) -> dict[str, Any]:
    metadata = {"status": "200", "message": "OK", "resultset": {"count": count}}
    return {"metadata": metadata, "results": rows}


def _zip(name: str, content: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    return stream.getvalue()


def test_a_day_with_no_filings_can_have_no_results_list() -> None:
    """건수가 0인 날은 목록이 비어 있어도 오류가 아니라 빈 결과다."""
    assert _client(_payload(None, 0)).documents(DAY) == []
    assert _client(_payload(None, "0")).documents(DAY) == []


def test_a_list_shorter_than_the_count_is_an_error() -> None:
    """알려 준 건수보다 목록이 짧으면 빠진 서류를 모른 채 넘기지 않는다."""
    row = {"seqNumber": 1, "docID": "S1000001", "edinetCode": "E00001"}
    with pytest.raises(ApiError, match="건수"):
        _client(_payload([row], 2)).documents(DAY)


def test_filter_codes_match_without_leading_zeros() -> None:
    """앞의 0을 빼고 적은 회사·서류 종류 코드도 같은 코드로 맞춘다."""
    rows = [
        {"seqNumber": 1, "docID": "S1000001", "edinetCode": "E00001", "docTypeCode": "010"},
        {"seqNumber": 2, "docID": "S1000002", "edinetCode": "E00002", "docTypeCode": "120"},
    ]
    client = _client(_payload(rows, 2))
    assert [row["seqNumber"] for row in client.documents(DAY, edinet_codes="E1")] == [1]
    assert [row["seqNumber"] for row in client.documents(DAY, doc_types="10")] == [1]
    assert [row["seqNumber"] for row in client.documents(DAY, doc_types="\uff10\uff11\uff10")] == [
        1
    ]


def test_blank_csv_rows_do_not_become_companies_or_values() -> None:
    """구분자만 있는 빈 줄은 회사나 값으로 세지 않는다."""
    stream = io.StringIO(newline="")
    csv.writer(stream).writerows(
        [
            ("ダウンロード実行日", "2026年12月25日現在", "件数", "1件"),
            ("ＥＤＩＮＥＴコード", "提出者名"),
            ("E00001", "見本株式会社"),
            ("", ""),
            (" ", " "),
        ]
    )
    body = _zip("EdinetcodeDlInfo.csv", stream.getvalue().encode("cp932"))
    rows = code_list(transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))
    assert [row["edinetCode"] for row in rows] == ["E00001"]

    values = io.StringIO(newline="")
    writer = csv.writer(values, delimiter="\t", quoting=csv.QUOTE_ALL)
    writer.writerow(VALUE_HEADER)
    writer.writerow(
        ("a:Sales", "項目", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", "100")
    )
    writer.writerow(("",) * len(VALUE_HEADER))
    body = _zip("a.csv", values.getvalue().encode("utf-16-le"))
    client = EdinetClient(
        KEY, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0)
    )
    assert [row["value"] for row in client.values("S100ABCD")] == ["100"]
