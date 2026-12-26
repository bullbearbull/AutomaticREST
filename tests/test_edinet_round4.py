"""일본 EDINET 프리셋 4차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Mapping

import pytest

from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets.edinet import SERVICE, EdinetClient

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


def _zip(files: Mapping[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return stream.getvalue()


def _tsv(*rows: tuple[str, ...]) -> bytes:
    stream = io.StringIO(newline="")
    csv.writer(stream, delimiter="\t", quoting=csv.QUOTE_ALL).writerows([VALUE_HEADER, *rows])
    return stream.getvalue().encode("utf-16-le")


@pytest.mark.parametrize(
    ("answer", "code", "text"),
    [
        ({"statusCode": 401, "message": "Access denied"}, "401", "API 키가 맞는지"),
        ({"statusCode": 429, "message": "Too Many Requests"}, "429", "Too Many"),
    ],
)
def test_lowercase_status_code_error_is_recognized(
    answer: dict[str, object], code: str, text: str
) -> None:
    """소문자 statusCode 오류 응답도 코드와 종류를 맞게 해석한다."""
    body = json.dumps(answer).encode("utf-8")
    client = EdinetClient(
        KEY, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0)
    )
    with pytest.raises(ApiError, match=text) as info:
        client.documents(DAY)
    assert (info.value.service, info.value.code, info.value.status) == (SERVICE, code, 200)
    assert isinstance(info.value, ApiLimitExceeded) == (code == "429")


def test_windows_separator_in_zip_entry_name_is_stripped() -> None:
    """ZIP 안의 경로가 역슬래시여도 fileName에는 폴더를 뺀 이름만 남긴다."""
    row = ("a:Sales", "項目", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", "100")
    body = _zip({r"XBRL_TO_CSV\jpcrp030000-asr-001.csv": _tsv(row)})
    client = EdinetClient(
        KEY, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0)
    )
    (found,) = client.values(DOC)
    assert found["fileName"] == "jpcrp030000-asr-001.csv"
