"""대만 증권거래소 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import (
    INVALID_RESPONSE,
    ApiError,
    OutboundRequiredError,
    RateLimiter,
)
from automaticrest.collect.presets.twse import (
    BASE_URL,
    INDUSTRIES,
    SERVICE,
    TwseClient,
    collect_twse,
)


class _Server:
    """받은 주소를 적고, 자료 이름을 담은 행 하나를 돌려주는 전송."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        name = url.removeprefix(f"{BASE_URL}/opendata/")
        self.names.append(name)
        return 200, json.dumps([{"公司代號": "2330", "資料": name}], ensure_ascii=False).encode()


def _client(status: int, body: bytes) -> TwseClient:
    return TwseClient(transport=lambda _url, _timeout: (status, body), limiter=RateLimiter(0.0))


@pytest.mark.parametrize(
    ("read", "name"),
    [
        (TwseClient.companies, "t187ap03_L"),
        (TwseClient.announcements, "t187ap04_L"),
        (TwseClient.monthly_revenues, "t187ap05_L"),
        (TwseClient.income_statements, "t187ap06_L_ci"),
        (lambda client: client.income_statements("fh"), "t187ap06_L_fh"),
        (lambda client: client.balance_sheets("basi"), "t187ap07_L_basi"),
    ],
)
def test_each_table_has_its_address(
    read: Callable[[TwseClient], list[dict[str, Any]]], name: str
) -> None:
    server = _Server()
    rows = read(TwseClient(transport=server, limiter=RateLimiter(0.0)))
    assert rows == [{"公司代號": "2330", "資料": name}]
    assert server.names == [name]


def test_blanks_around_names_and_values_are_removed() -> None:
    body = json.dumps(
        [{"主旨 ": " 公告\n第二行 ", "外國企業註冊地國": "KY 開曼群島   ", "數": 1, "空": None}]
    )
    assert _client(200, body.encode()).announcements() == [
        {"主旨": "公告\n第二行", "外國企業註冊地國": "KY 開曼群島", "數": 1, "空": None}
    ]


def test_no_rows_is_an_empty_result() -> None:
    assert _client(200, b"[]").announcements() == []


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (307, b"<html>moved</html>", "307"),
        (500, b"[]", "500"),
        (200, b"<html>blocked</html>", INVALID_RESPONSE),
        (200, b'{"message": "blocked"}', INVALID_RESPONSE),
        (200, b'["blocked"]', INVALID_RESPONSE),
        (200, b"", INVALID_RESPONSE),
    ],
)
def test_an_answer_of_another_shape_is_an_error(status: int, body: bytes, code: str) -> None:
    with pytest.raises(ApiError) as info:
        _client(status, body).companies()
    assert (info.value.service, info.value.code, info.value.status) == (SERVICE, code, status)
    assert "blocked" not in str(info.value)


def test_a_wrong_industry_is_refused() -> None:
    server = _Server()
    client = TwseClient(transport=server, limiter=RateLimiter(0.0))
    for read in (client.income_statements, client.balance_sheets):
        with pytest.raises(ValueError, match="업종"):
            read("../x")
    assert server.names == []


def test_nothing_is_sent_without_an_outlet() -> None:
    with pytest.raises(OutboundRequiredError):
        TwseClient(limiter=RateLimiter(0.0)).companies()


def test_numeric_references_in_text_values_are_decoded() -> None:
    body = json.dumps(
        [
            {
                "公司名稱": "王&#22531;明",
                "主旨": "&#x5803;字&#48;號 &amp; &lt;2&gt;",
                "數": 1,
                "空": None,
            }
        ]
    )
    assert _client(200, body.encode()).companies() == [
        {"公司名稱": "王堃明", "主旨": "堃字0號 &amp; &lt;2&gt;", "數": 1, "空": None}
    ]


def test_references_to_unusable_characters_stay_as_they_are() -> None:
    body = json.dumps([{"主旨": "&#0; &#x0; &#xD800; &#99999999; &#x110000;"}])
    assert _client(200, body.encode()).companies() == [
        {"主旨": "&#0; &#x0; &#xD800; &#99999999; &#x110000;"}
    ]


def test_speaker_time_is_filled_to_six_digits() -> None:
    body = json.dumps(
        [
            {"發言時間": "70003", "主旨": "70003"},
            {"發言時間": "140147"},
            {"發言時間": "7000"},
            {"發言時間": ""},
            {"發言時間": "09:00:03"},
            {"發言時間": None},
        ]
    )
    rows = _client(200, body.encode()).announcements()
    assert [row["發言時間"] for row in rows] == [
        "070003",
        "140147",
        "007000",
        "",
        "09:00:03",
        None,
    ]
    assert rows[0]["主旨"] == "70003"


def test_every_table_is_saved(tmp_path: Path) -> None:
    server = _Server()
    paths = collect_twse(tmp_path / "out", transport=server, limiter=RateLimiter(0.0))
    assert [path.name for path in paths] == [
        "twse_companies.csv",
        "twse_income_statements.csv",
        "twse_balance_sheets.csv",
        "twse_monthly_revenues.csv",
        "twse_announcements.csv",
    ]
    with paths[1].open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(row["industry"], row["資料"]) for row in rows] == [
        (industry, f"t187ap06_L_{industry}") for industry in INDUSTRIES
    ]
    assert len(server.names) == 3 + 2 * len(INDUSTRIES)
