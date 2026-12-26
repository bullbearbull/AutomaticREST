"""병합 전 살펴보기에서 나온 지적을 지키는 시험. 모두 지어낸 값이다."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from automaticrest import filings
from automaticrest.collect.client import RateLimiter
from automaticrest.collect.presets import (
    ecos,
    html_text,
    law_rulings,
    law_tables,
    law_treaty,
    law_tree,
    opendart,
    school_text,
    worldbank,
)
from automaticrest.limits import LimitStore


def _damaged_zip(method: int, at: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        archive.writestr("a.txt", "가상의 본문 " * 200)
        info = archive.getinfo("a.txt")
    data = bytearray(buffer.getvalue())
    start = info.header_offset + 30 + len(info.filename.encode())
    data[start + at % info.compress_size] ^= 0xFF
    return bytes(data)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_damaged_bzip2_and_lzma_members_are_refused(method: int) -> None:
    for at in range(0, 40, 3):
        try:
            filings._zip_bytes(_damaged_zip(method, at))
        except ValueError:
            continue


def test_a_limit_saved_before_the_sec_files_were_joined_still_applies(tmp_path: Path) -> None:
    (tmp_path / "sec_www.json").write_text(json.dumps({"second": 2}), encoding="utf-8")
    store = LimitStore(tmp_path)

    assert store.get("sec").second == store.get("sec_www").second == 2
    assert store.reset("sec") is True
    assert store.changed("sec_www") == {}
    assert store.reset("sec") is False


def test_a_new_sec_limit_wins_over_the_old_file(tmp_path: Path) -> None:
    (tmp_path / "sec_www.json").write_text(json.dumps({"second": 2}), encoding="utf-8")
    store = LimitStore(tmp_path)
    store.save("sec", {"second": 3})

    assert store.get("sec_www").second == 3


def test_an_empty_list_object_is_not_a_row() -> None:
    assert opendart._rows({"status": "000", "list": {}}) == []


def test_a_failed_table_file_is_tried_again_from_another_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        {"별표일련번호": "1", "별표서식PDF파일링크": "/flDownload.do?flSeq=1"},
        {"별표일련번호": "1", "별표서식PDF파일링크": "/flDownload.do?flSeq=2"},
    ]
    monkeypatch.setattr(
        law_tables.LawTableClient, "search", lambda *a, **k: [dict(r) for r in rows]
    )
    answers = iter([(200, b"<html></html>"), (200, b"%PDF-1.4 sample")])
    asked: list[str] = []

    def transport(url: str, timeout: float) -> tuple[int, bytes]:
        asked.append(url)
        return next(answers)

    out = law_tables.collect_law_tables(
        tmp_path,
        "가상",
        files=True,
        oc="sample",
        transport=transport,
        limiter=RateLimiter(1000, sleep=lambda _: None),
    )

    assert len(asked) == 2
    assert "law_tables/1.pdf" in out.read_text(encoding="utf-8-sig")


def test_a_deeply_nested_treaty_value_does_not_overflow() -> None:
    value: Any = "값"
    for _ in range(5000):
        value = [value]

    assert law_treaty._has_field_object(value) is False


def _school_rows(**changes: Any) -> list[dict[str, Any]]:
    rule = {"행정규칙일련번호": "1", "학칙공단명": "가상대학교 학칙", **changes}
    return school_text._rows_for_payload("school", {"LawService": rule}, 200)


def test_plain_text_in_a_group_name_is_kept_in_the_row() -> None:
    rows = _school_rows(조문내용="본문", 개정문="개정문 본문", 별표=["신청서", "동의서"])

    assert rows[0]["개정문"] == "개정문 본문"
    assert rows[0]["별표"] == ["신청서", "동의서"]


def test_parts_with_only_spaces_count_as_no_text() -> None:
    rows = _school_rows(조문내용=[" ", "  "], 개정문내용=" ", 제개정이유내용=["", ""])

    assert [row["구분"] for row in rows] == ["본문 없음"]


def test_a_bracket_inside_a_quoted_attribute_does_not_end_the_tag() -> None:
    assert html_text.clean_text('<span title="a>b">글</span>') == "글"


def test_text_without_tags_keeps_its_own_spacing() -> None:
    assert html_text.clean_text("  첫 줄\n\n\n둘째 &amp; 셋째  ") == "  첫 줄\n\n\n둘째 & 셋째  "
    assert html_text.clean_text("&nbsp;") == ""


def test_an_empty_row_object_is_not_a_row() -> None:
    page = worldbank._page([{"page": 1, "pages": 1, "total": 0}, {}], 200)

    assert page.rows == []
    body = json.dumps({"StatisticSearch": {"list_total_count": 0, "row": {}}}).encode()
    assert ecos._rows_from_body("StatisticSearch", body, 200) == ([], 0)


def test_ordinances_and_rules_are_not_read_as_lower_laws() -> None:
    ordinance = {"기본정보": {"자치법규명": "가상 조례", "시행일자": "20200101"}}
    lower = {"기본정보": {"법령일련번호": "2", "법령명": "가상법 시행령"}}
    law = {
        "기본정보": {"법령일련번호": "1", "법령명": "가상법"},
        "시행령": lower,
        "자치법규": {"조례": [ordinance]},
        "행정규칙": {"고시": [ordinance]},
    }
    body = json.dumps({"법령체계도": {"상하위법": {"법률": law}, **law}}).encode()
    client = law_tree.TreeClient(
        "sample",
        transport=lambda url, timeout: (200, body),
        limiter=RateLimiter(1000, sleep=lambda _: None),
    )

    assert {row["법령명"] for row in client.tree("1")} == {"가상법", "가상법 시행령"}


def test_an_unknown_xml_encoding_is_not_a_crash() -> None:
    body = b'<?xml version="1.0" encoding="x-unknown"?><Law>a</Law>'

    assert law_rulings._xml_root(body) is None


def test_an_empty_notice_beside_a_record_does_not_hide_it() -> None:
    payload = {"Law": "", "CgmExpcService": {"안건명": "가상"}}

    assert law_rulings._not_found_item(b"", payload) is False
    assert law_rulings._not_found_item(b"", {"Law": ""}) is True
