"""국가법령정보 법령용어 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_terms as lt

TEST_OC = "law-term-oc-1234567890"
LIMITER = c.RateLimiter(0.0)


def _json(payload: object) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


def _meaning(**kw: Any) -> dict[str, Any]:
    vals = [1234, "선박", "船舶", 5678, "해운", "민법", "사람이나 짐을 실어 나르는 배."]
    return {**dict(zip(lt.FIELDS, vals, strict=True)), **kw}


def _answer(value: object, root: str = "바깥루트", key: str = "안쪽키") -> dict[str, Any]:
    return {root: {key: value}}


class Fake:
    def __init__(self, *replies: tuple[int, bytes] | Callable[[str], Exception]) -> None:
        self.replies = list(replies)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        reply = self.replies.pop(0)
        if callable(reply):
            raise reply(url)
        return reply


def _client(fake: Fake) -> lt.TermClient:
    return lt.TermClient(TEST_OC, transport=fake, limiter=LIMITER)


def _collect(tmp_path: Path, terms: Any, fake: Fake) -> Path:
    return lt.collect_law_terms(tmp_path, terms, oc=TEST_OC, transport=fake, limiter=LIMITER)


def _error(fake: Fake, term: str = "선박") -> c.ApiError:
    with pytest.raises(c.ApiError) as err:
        _client(fake).term(term)
    return err.value


def test_constants_and_request_url() -> None:
    assert lt.SERVICE == "law" and lt.BASE_URL == "https://www.law.go.kr/DRF"
    assert lt.SERVICE_PATH == "/lawService.do" and lt.TARGET_VALUE == "lstrm"
    assert lt.CSV_NAME == "law_terms.csv" and lt.SOURCE_VALUE == "법제처 국가법령정보센터"
    named = (
        "법령용어일련번호 법령용어명_한글 법령용어명_한자 법령용어코드 "
        "법령용어코드명 출처 법령용어정의"
    )
    assert list(lt.FIELDS) == named.split()
    fake = Fake(_json(_answer(_meaning())))
    _client(fake).term("선 박&x=1")
    url = fake.urls[0]
    assert url.startswith(f"{lt.BASE_URL}{lt.SERVICE_PATH}?")
    assert "선 박&x=1" not in url and "%" in url
    query = _query(url)
    assert query["OC"] == [TEST_OC] and query["target"] == ["lstrm"]
    assert query["type"] == ["JSON"] and query["query"] == ["선 박&x=1"]


def test_one_meaning_becomes_a_row_in_the_guide_order() -> None:
    rows = _client(Fake(_json(_answer(_meaning())))).term("선박")
    assert rows[0][lt.TERM_COLUMN] == "선박" and rows[0][lt.ORDER_COLUMN] == 1
    mapped = [lt.COLUMN_NAMES.get(name, name) for name in lt.FIELDS]
    assert list(rows[0]) == [lt.TERM_COLUMN, lt.ORDER_COLUMN, *mapped, lt.SOURCE_COLUMN]
    assert rows[0]["용어출처"] == "민법" and rows[0][lt.SOURCE_COLUMN] == lt.SOURCE_VALUE
    assert rows[0]["법령용어일련번호"] == 1234 and rows[0]["법령용어명_한글"] == "선박"


def test_meanings_may_be_a_list_or_one_object_under_any_outer_key() -> None:
    first = _meaning(법령용어일련번호=1, 출처="민법", 법령용어정의="첫째")
    second = _meaning(법령용어일련번호=2, 출처="상법", 법령용어정의="둘째")
    rows = _client(Fake(_json(_answer([first, second])))).term("선박")
    assert [r[lt.ORDER_COLUMN] for r in rows] == [1, 2]
    assert [r["용어출처"] for r in rows] == ["민법", "상법"]
    assert [r["법령용어정의"] for r in rows] == ["첫째", "둘째"]
    assert all(r[lt.TERM_COLUMN] == "선박" for r in rows)
    base = _client(Fake(_json(_meaning()))).term("선박")
    payloads = [
        _answer(_meaning()),
        _answer([_meaning()]),
        _answer(_meaning(), "다른루트", "다른키"),
        {"a": {"b": _meaning()}},
    ]
    assert all(_client(Fake(_json(p))).term("선박") == base for p in payloads)


def test_fields_as_equal_length_lists_become_rows() -> None:
    cols = {
        "법령용어명_한글": ["선박", "배"],
        "출처": ["민법", None],
        "법령용어정의": ["첫째", "둘째"],
        "비고": ["가", "나"],
    }
    rows = _client(Fake(_json(_answer(cols)))).term("선박")
    assert [r[lt.ORDER_COLUMN] for r in rows] == [1, 2]
    got = [(r["법령용어명_한글"], r["용어출처"], r["법령용어정의"], r["비고"]) for r in rows]
    assert got == [("선박", "민법", "첫째", "가"), ("배", "", "둘째", "나")]
    assert rows[0]["법령용어일련번호"] == "" and rows[0][lt.SOURCE_COLUMN] == lt.SOURCE_VALUE


def test_unknown_term_is_empty_but_no_known_field_is_an_error() -> None:
    cols: dict[str, Any] = {"법령용어명_한글": [], "출처": []}
    for payload in (_answer([]), _answer(cols), _answer({"totalCnt": "0"})):
        assert _client(Fake(_json(payload))).term("없는말") == []
    bad = [_answer({"다른필드": "값"}), {}, _answer({"totalCnt": "1", "목록": [{"x": 1}]})]
    for payload in bad:
        assert _error(Fake(_json(payload))).code == "invalid-response"
    doc = lt.TermClient.term.__doc__ or ""
    assert "모르는 용어" in doc and "짐작" in doc


def test_missing_or_null_fields_are_empty_and_unknown_fields_are_kept() -> None:
    meaning = {"법령용어정의": None, "비고": "  메모 그대로  ", "빈칸": None}
    meaning["법령용어명_한글"] = "선박"
    row = _client(Fake(_json(_answer(meaning)))).term("선박")[0]
    empty = [row[n] for n in ("법령용어일련번호", "법령용어명_한자", "용어출처", "법령용어정의")]
    assert empty == [""] * 4 and row["빈칸"] == ""
    assert row["비고"] == "  메모 그대로  " and row["법령용어명_한글"] == "선박"
    text = _meaning(
        법령용어정의="  앞뒤 공백 그대로  ", 법령용어일련번호=1234, 법령용어코드="005678"
    )
    kept = _client(Fake(_json(_answer(text)))).term("선박")[0]
    assert kept["법령용어정의"] == "  앞뒤 공백 그대로  " and kept["법령용어코드"] == "005678"


def test_rows_columns_and_errors_mask_the_key() -> None:
    meaning = _meaning(법령용어정의=f"정의 {TEST_OC} 끝", 법령용어코드명=f"이름 {TEST_OC} 끝")
    rows = _client(Fake(_json(_answer(meaning)))).term("선박")
    assert TEST_OC not in str(rows)
    assert all("****" in rows[0][n] for n in ("법령용어정의", "법령용어코드명"))
    cols = {"법령용어명_한글": ["선박"], "법령용어정의": [f"열쇠 {TEST_OC}"]}
    masked = _client(Fake(_json(_answer(cols)))).term("선박")
    assert TEST_OC not in str(masked) and "****" in masked[0]["법령용어정의"]
    msg = f"등록되지 않은 열쇠입니다: {TEST_OC}"
    body = _json({"result": "사용자 정보 검증에 실패하였습니다.", "msg": msg})
    err = _error(Fake(body))
    assert err.code == "access-denied" and TEST_OC not in err.message
    assert "****" in err.message and "사용자 정보 검증에 실패하였습니다." in err.message


def test_bad_answers_and_shapes_are_api_errors() -> None:
    columns = [
        {"법령용어명_한글": ["선박", "배"], "출처": ["민법"]},
        {"법령용어명_한글": ["선박"], "출처": "민법"},
    ]
    cases = [
        (b'{"a": 1}', 500, "500"),
        (b"<html>not json</html>", 200, "invalid-response"),
        (b"not-json", 200, "invalid-response"),
        (b'[{"a": 1}]', 200, "invalid-response"),
        (b'{"result": 1, "msg": 2}', 200, "invalid-response"),
        (_json(_answer([_meaning(), "문자열"]))[1], 200, "invalid-response"),
        *[(_json(_answer(cols))[1], 200, "invalid-response") for cols in columns],
    ]
    for body, status, code in cases:
        err = _error(Fake((status, body)))
        assert err.code == code and err.status == status and err.service == lt.SERVICE


def test_bad_terms_and_lists_stop_before_sending(tmp_path: Path) -> None:
    bad_terms: tuple[Any, ...] = ("", "   ", "\n", "선\n박", "선박\r", 123)
    for name in bad_terms:
        fake = Fake()
        with pytest.raises(ValueError) as err:
            _client(fake).term(name)
        assert fake.urls == [] and "선박" not in str(err.value) and "123" not in str(err.value)
    for terms in ([], ["선박", ""], ["선박", "a\nb"], [123], 123, None, b"x"):
        fake = Fake()
        with pytest.raises(ValueError):
            _collect(tmp_path, terms, fake)
        assert fake.urls == []


def test_collect_law_terms_writes_csv_and_fetches_duplicates_once(tmp_path: Path) -> None:
    fake = Fake(_json(_answer(_meaning(법령용어정의="=SUM(A1)"))), _json(_answer(_meaning())))
    path = _collect(tmp_path / "nested", ["선박", "선박", " 선박 ", "배"], fake)
    assert path.name == lt.CSV_NAME and path.parent == tmp_path / "nested"
    assert fake.urls and [_query(url)["query"][0] for url in fake.urls] == ["선박", "배"]
    text = path.read_text(encoding="utf-8-sig")
    mapped = [lt.COLUMN_NAMES.get(n, n) for n in lt.FIELDS]
    header = [lt.TERM_COLUMN, lt.ORDER_COLUMN, *mapped, lt.SOURCE_COLUMN]
    assert text.splitlines()[0] == ",".join(header)
    assert "'=SUM(A1)" in text and lt.SOURCE_VALUE in text and "배" in text
