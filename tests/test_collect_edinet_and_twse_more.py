"""일본 EDINET과 대만 거래소 프리셋의 추가 회귀 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Mapping

from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets.edinet import EdinetClient, code_list

KEY = "0123456789abcdef0123456789abcdef"
DOC = "S100ABCD"


def _zip(files: Mapping[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return stream.getvalue()


def test_a_nondisclosed_pdf_is_an_empty_result() -> None:
    """값이 없는 비공개 서류가 PDF로 와도 빈 목록이다."""
    urls: list[str] = []

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        urls.append(url)
        return 200, b"%PDF-1.7\n% fake non-disclosure notice\n"

    rows = EdinetClient(KEY, transport=send, limiter=RateLimiter(0.0)).values(DOC)
    assert rows == []
    assert len(urls) == 1


def test_an_unknown_full_width_column_keeps_its_name() -> None:
    """이름을 모르는 전각 칸도 받은 이름 그대로 남긴다."""
    stream = io.StringIO(newline="")
    title = ("ダウンロード実行日", "2026年12月25日現在", "件数", "1件")
    header = ("ＥＤＩＮＥＴコード", "新しい項目\uff08仮\uff09")
    csv.writer(stream).writerows([title, header, ("E00001", "a")])
    body = _zip({"EdinetcodeDlInfo.csv": stream.getvalue().encode("cp932")})
    rows = code_list(transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))
    assert rows == [{"edinetCode": "E00001", "新しい項目\uff08仮\uff09": "a"}]
