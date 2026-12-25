"""일본 EDINET 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import io
import json
import traceback
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import (
    INVALID_RESPONSE,
    ApiError,
    ApiLimitExceeded,
    ApiResponseTooLargeError,
    MissingApiKeyError,
    RateLimiter,
)
from automaticrest.collect.presets import edinet
from automaticrest.collect.presets.edinet import (
    CODES_SERVICE,
    KEY_ENV_VAR,
    SERVICE,
    EdinetClient,
    code_list,
    collect_edinet,
    collect_edinet_codes,
    days,
)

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
CODE_HEADER = (
    "ＥＤＩＮＥＴコード",
    "提出者種別",
    "上場区分",
    "連結の有無",
    "資本金",
    "決算日",
    "提出者名",
    "提出者名\uff08英字\uff09",
    "提出者名\uff08ヨミ\uff09",
    "所在地",
    "提出者業種",
    "証券コード",
    "提出者法人番号",
)


class _Server:
    """경로마다 정해 둔 응답을 돌려주는 전송. 서류 목록은 날짜로 찾는다."""

    def __init__(self, answers: Mapping[str, object], status: int = 200) -> None:
        self._answers = answers
        self._status = status
        self.queries: list[dict[str, str]] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.queries.append(query)
        answer = self._answers[query.get("date", parts.path.rsplit("/", 1)[1])]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return self._status, body


def _client(answers: Mapping[str, object], status: int = 200) -> EdinetClient:
    return EdinetClient(KEY, transport=_Server(answers, status), limiter=RateLimiter(0.0))


def _calls(client: EdinetClient) -> list[Callable[[], object]]:
    """키를 쓰는 두 가지 요청."""
    return [lambda: client.documents(DAY), lambda: client.values(DOC)]


def _document(number: int, **given: Any) -> dict[str, Any]:
    row = {"seqNumber": number, "docID": f"S100000{number}", "edinetCode": "E00001"}
    return {**row, "docTypeCode": "120", "csvFlag": "1", **given}


def _documents(*rows: object) -> dict[str, Any]:
    metadata = {"title": "提出された書類を把握するためのAPI", "status": "200", "message": "OK"}
    return {"metadata": metadata, "results": list(rows)}


def _zip(files: Mapping[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return stream.getvalue()


def _locked_zip(*, flag_bit: int | None = None, method: int | None = None) -> bytes:
    """암호가 걸렸거나 압축 방법을 모르는 ZIP. 로컬 헤더와 중앙 디렉터리를 함께 고친다."""
    body = bytearray(_zip({"a.csv": _tsv(_value("a:Sales", "100"))}))
    starts = (0, body.rfind(b"PK\x01\x02"))
    for at, flags_at, method_at in zip(starts, (6, 8), (8, 10), strict=True):
        if flag_bit is not None:
            flags = int.from_bytes(body[at + flags_at : at + flags_at + 2], "little")
            body[at + flags_at : at + flags_at + 2] = (flags | 1 << flag_bit).to_bytes(2, "little")
        if method is not None:
            body[at + method_at : at + method_at + 2] = method.to_bytes(2, "little")
    return bytes(body)


def _tsv(*rows: tuple[str, ...], header: tuple[str, ...] = VALUE_HEADER) -> bytes:
    stream = io.StringIO(newline="")
    csv.writer(stream, delimiter="\t", quoting=csv.QUOTE_ALL).writerows([header, *rows])
    return stream.getvalue().encode("utf-16-le")


def _value(element: str, value: str, context: str = "CurrentYearDuration") -> tuple[str, ...]:
    return (element, "項目", context, "当期", "連結", "期間", "JPY", "円", value)


def _codes(*rows: tuple[str, ...], header: tuple[str, ...] = CODE_HEADER) -> bytes:
    stream = io.StringIO(newline="")
    title = ("ダウンロード実行日", "2026年12月25日現在", "件数", f"{len(rows)}件")
    csv.writer(stream).writerows([title, header, *rows])
    return _zip({"EdinetcodeDlInfo.csv": stream.getvalue().encode("cp932")})


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_the_key_and_the_day_are_sent() -> None:
    server = _Server({DAY: _documents()})
    client = EdinetClient(KEY, transport=server, limiter=RateLimiter(0.0))
    assert client.documents(DAY) == []
    assert server.queries == [{"date": DAY, "type": "2", "Subscription-Key": KEY}]
    assert KEY not in repr(client)


def test_the_key_can_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    with pytest.raises(MissingApiKeyError, match=KEY_ENV_VAR):
        EdinetClient()
    monkeypatch.setenv(KEY_ENV_VAR, KEY)
    server = _Server({DAY: _documents()})
    EdinetClient(transport=server, limiter=RateLimiter(0.0)).documents(DAY)
    assert server.queries[0]["Subscription-Key"] == KEY


def test_every_document_of_the_day_is_a_row() -> None:
    withdrawn = {"seqNumber": 2, "docID": "S1000002", "edinetCode": None, "docTypeCode": None}
    rows = _client({DAY: _documents(_document(1), withdrawn)}).documents(DAY)
    assert rows == [{"date": DAY, **_document(1)}, {"date": DAY, **withdrawn}]


@pytest.mark.parametrize(
    ("given", "numbers"),
    [
        ({"edinet_codes": ["E00001"]}, [1, 2]),
        ({"doc_types": ["120", "160"]}, [1, 3]),
        ({"edinet_codes": ["E00001"], "doc_types": ["120"]}, [1]),
        ({"edinet_codes": ["E99999"]}, []),
    ],
)
def test_only_the_wanted_documents(given: dict[str, list[str]], numbers: list[int]) -> None:
    listed = _documents(
        _document(1),
        _document(2, docTypeCode="180"),
        _document(3, edinetCode="E00002", docTypeCode="160"),
        _document(4, edinetCode=None, docTypeCode=None),
    )
    rows = _client({DAY: listed}).documents(DAY, **given)
    assert [row["seqNumber"] for row in rows] == numbers


def test_one_filter_value_can_be_a_string() -> None:
    listed = _documents(
        _document(1),
        _document(2, docTypeCode="180"),
        _document(3, edinetCode="E00002", docTypeCode="120"),
    )
    client = _client({DAY: listed})
    by_code = client.documents(DAY, edinet_codes="E00001")
    assert [row["seqNumber"] for row in by_code] == [1, 2]
    assert by_code == client.documents(DAY, edinet_codes=["E00001"])
    by_type = client.documents(DAY, doc_types="180")
    assert [row["seqNumber"] for row in by_type] == [2]
    assert by_type == client.documents(DAY, doc_types=["180"])


def test_the_values_of_every_file_are_read() -> None:
    text = '첫 줄 "인용"\r\n둘째\t줄'
    body = _zip(
        {
            "XBRL_TO_CSV/jpcrp030000-asr-001.csv": b"\xff\xfe" + _tsv(_value("a:Sales", "100")),
            "XBRL_TO_CSV/jpaud-aar-cn-001.csv": _tsv(_value("b:Audit", text), _value("b:Nil", "-")),
        }
    )
    server = _Server({DOC: body})
    rows = EdinetClient(KEY, transport=server, limiter=RateLimiter(0.0)).values(DOC)
    assert server.queries == [{"type": "5", "Subscription-Key": KEY}]
    assert rows[0] == {
        "docID": DOC,
        "fileName": "jpcrp030000-asr-001.csv",
        "elementId": "a:Sales",
        "itemName": "項目",
        "contextId": "CurrentYearDuration",
        "relativeYear": "当期",
        "consolidated": "連結",
        "periodOrInstant": "期間",
        "unitId": "JPY",
        "unit": "円",
        "value": "100",
    }
    assert [(row["fileName"], row["elementId"], row["value"]) for row in rows[1:]] == [
        ("jpaud-aar-cn-001.csv", "b:Audit", text),
        ("jpaud-aar-cn-001.csv", "b:Nil", "-"),
    ]


def test_only_the_wanted_elements() -> None:
    values = [_value("a:Sales", "100"), _value("a:Sales", "90", "Prior1Year"), _value("a:X", "1")]
    client = _client({DOC: _zip({"a.csv": _tsv(*values)})})
    assert [row["value"] for row in client.values(DOC, ["a:Sales"])] == ["100", "90"]
    assert client.values(DOC, ["a:Other"]) == []


def test_one_element_can_be_a_string() -> None:
    values = [_value("a:Sales", "100"), _value("a:Other", "1")]
    client = _client({DOC: _zip({"a.csv": _tsv(*values)})})
    found = client.values(DOC, "a:Sales")
    assert [row["value"] for row in found] == ["100"]
    assert found == client.values(DOC, ["a:Sales"])


def test_a_document_without_values_is_an_empty_result() -> None:
    answer = {"metadata": {"title": "", "status": "404", "message": "Not Found"}}
    assert _client({DOC: answer}).values(DOC) == []
    with pytest.raises(ApiError, match="404"):
        _client({DAY: answer}).documents(DAY)


@pytest.mark.parametrize("http_status", [200, 400])
@pytest.mark.parametrize(
    ("answer", "code", "text"),
    [
        ({"metadata": {"status": "400", "message": "Bad Request"}}, "400", "10년이 지나지 않은"),
        ({"StatusCode": 401, "message": "Access denied"}, "401", "denied API 키가 맞는지"),
        ({"metadata": {"status": "500", "message": "Internal"}}, "500", "Internal"),
        ({"StatusCode": 429, "message": "Too Many Requests"}, "429", "Too Many"),
    ],
)
def test_an_error_in_the_body_is_an_error(
    answer: dict[str, object], code: str, text: str, http_status: int
) -> None:
    client = _client({DAY: answer, DOC: answer}, http_status)
    for call in _calls(client):
        with pytest.raises(ApiError, match=text) as info:
            call()
        found = info.value
        assert (found.service, found.code, found.status) == (SERVICE, code, http_status)
        assert isinstance(found, ApiLimitExceeded) == (code == "429")


@pytest.mark.parametrize("body", [b"<html>closed</html>", b"[]", b"{}", b"", b'{"metadata": 1}'])
def test_an_answer_of_another_shape_is_an_error(body: bytes) -> None:
    client = _client({DAY: body, DOC: body})
    for call in _calls(client):
        with pytest.raises(ApiError, match="점검 중") as info:
            call()
        assert info.value.code == INVALID_RESPONSE
        assert "closed" not in str(info.value)
    with pytest.raises(ApiError) as info:
        _client({DAY: body}, 503).documents(DAY)
    assert (info.value.code, info.value.status) == ("503", 503)


@pytest.mark.parametrize("rows", [None, {}, ["S1000001"]])
def test_a_list_of_another_shape_is_an_error(rows: object) -> None:
    with pytest.raises(ApiError, match="서류 목록이 없습니다"):
        _client({DAY: {**_documents(), "results": rows}}).documents(DAY)


@pytest.mark.parametrize(
    ("body", "text"),
    [
        (b"PK broken", "ZIP을 열 수 없습니다"),
        (_zip({"readme.txt": b"a"}), "CSV 파일이 없습니다"),
        (_zip({"a.csv": b""}), "칸이"),
        (_zip({"a.csv": b"\x00\xd8"}), "해석하지 못했습니다"),
        (_zip({"a.csv": _tsv(header=("항목", "값"))}), "칸이"),
        (_zip({"a.csv": _tsv(("a:Sales", "100"))}), "칸이"),
    ],
)
def test_a_broken_zip_is_an_error(body: bytes, text: str) -> None:
    with pytest.raises(ApiError, match=text) as info:
        _client({DOC: body}).values(DOC)
    assert info.value.code == INVALID_RESPONSE


@pytest.mark.parametrize("body", [_locked_zip(flag_bit=0), _locked_zip(method=97)])
def test_a_zip_that_cannot_be_read_is_an_error(body: bytes) -> None:
    with pytest.raises(ApiError, match="ZIP을 열 수 없습니다") as info:
        _client({DOC: body}).values(DOC)
    assert info.value.code == INVALID_RESPONSE
    with pytest.raises(ApiError, match="ZIP을 열 수 없습니다"):
        code_list(transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))


def test_the_unzipped_size_has_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    content = _tsv(_value("a:Sales", "100"))
    body = _zip({"a.csv": content, "b.csv": content})
    monkeypatch.setattr(edinet, "MAX_UNZIPPED_BYTES", 2 * len(content))
    assert len(_client({DOC: body}).values(DOC)) == 2
    monkeypatch.setattr(edinet, "MAX_UNZIPPED_BYTES", 2 * len(content) - 1)
    with pytest.raises(ApiResponseTooLargeError):
        _client({DOC: body}).values(DOC)


@pytest.mark.parametrize(
    "date", ["", "20240625", "2024-6-25", "2024-02-30", "\uff12\uff10\uff12\uff14-06-25"]
)
def test_a_wrong_date_is_refused(date: str) -> None:
    server = _Server({})
    client = EdinetClient(KEY, transport=server, limiter=RateLimiter(0.0))
    with pytest.raises(ValueError, match="날짜"):
        client.documents(date)
    assert server.queries == []


@pytest.mark.parametrize("doc_id", ["", "S100ABC", "S100ABCDE", "s100abcd", "../../ab", "S100?a=1"])
def test_a_wrong_document_number_is_refused(doc_id: str) -> None:
    server = _Server({})
    client = EdinetClient(KEY, transport=server, limiter=RateLimiter(0.0))
    with pytest.raises(ValueError, match="서류 번호"):
        client.values(doc_id)
    assert server.queries == []


def test_the_days_of_a_period() -> None:
    assert days(DAY) == [DAY]
    assert days("2024-02-28", "2024-03-01") == ["2024-02-28", "2024-02-29", "2024-03-01"]
    assert len(days("2024-01-01", "2024-12-31")) == edinet.MAX_DAYS
    with pytest.raises(ValueError, match="최대"):
        days("2024-01-01", "2025-01-01")
    with pytest.raises(ValueError, match="앞설"):
        days(DAY, "2024-06-24")


def test_the_code_list_uses_the_names_of_the_document_list() -> None:
    listed = (
        *("E00001", "内国法人・組合", "上場", "有", "100", "3月31日", "見本株式会社", "SAMPLE Co."),
        *("ミホン", "東京都", "水産・農林業", "13760", "5010401023057"),
    )
    person = ("E00002", "個人\uff08組合発行者を除く\uff09", *[""] * 4, "見本太郎", *[""] * 6)
    urls: list[str] = []

    def send(url: str, timeout: float) -> tuple[int, bytes]:
        urls.append(url)
        return 200, _codes(listed, person)

    first, second = code_list(transport=send, limiter=RateLimiter(0.0))
    assert urls == [f"{edinet.CODES_URL}/searchdocument/codelist/Edinetcode.zip"]
    assert first == {
        "edinetCode": "E00001",
        "filerType": "内国法人・組合",
        "listed": "上場",
        "consolidated": "有",
        "capital": "100",
        "fiscalYearEnd": "3月31日",
        "filerName": "見本株式会社",
        "filerNameEnglish": "SAMPLE Co.",
        "filerNameKana": "ミホン",
        "address": "東京都",
        "industry": "水産・農林業",
        "secCode": "13760",
        "JCN": "5010401023057",
    }
    assert (second["edinetCode"], second["listed"], second["secCode"]) == ("E00002", "", "")


def test_a_new_column_of_the_code_list_keeps_its_name() -> None:
    body = _codes(("E00001", "a"), header=("ＥＤＩＮＥＴコード", "新しい項目"))
    rows = code_list(transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0))
    assert rows == [{"edinetCode": "E00001", "新しい項目": "a"}]


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (404, b"<html>none</html>", "404"),
        (200, b"<html>closed</html>", INVALID_RESPONSE),
        (200, _codes(header=("コード", "名前")), INVALID_RESPONSE),
        (200, _zip({"a.csv": "コード\r\n".encode("utf-16")}), INVALID_RESPONSE),
    ],
)
def test_a_code_list_of_another_shape_is_an_error(status: int, body: bytes, code: str) -> None:
    with pytest.raises(ApiError) as info:
        code_list(transport=lambda _url, _timeout: (status, body), limiter=RateLimiter(0.0))
    assert (info.value.service, info.value.code) == (CODES_SERVICE, code)


def test_the_key_is_hidden_in_errors_and_rows() -> None:
    client = _client({DAY: {"StatusCode": 401, "message": f"wrong {KEY}"}})
    with pytest.raises(ApiError) as info:
        client.documents(DAY)
    assert KEY not in "".join(traceback.format_exception(info.type, info.value, info.tb))
    (row,) = _client({DAY: _documents(_document(1, docDescription=KEY))}).documents(DAY)
    assert row["docDescription"] == "****"
    (row,) = _client({DOC: _zip({"a.csv": _tsv(_value("a:Sales", KEY))})}).values(DOC)
    assert row["value"] == "****"


def test_the_values_of_the_found_documents_are_saved(tmp_path: Path) -> None:
    other = _document(2, csvFlag="0")
    server = _Server(
        {
            DAY: _documents(_document(1), other, _document(3, docTypeCode="180")),
            "2024-06-26": _documents(),
            "S1000001": _zip({"a.csv": _tsv(_value("a:Sales", "100"))}),
        }
    )
    documents, values = collect_edinet(
        tmp_path / "out",
        DAY,
        "2024-06-26",
        doc_types=["120"],
        api_key=KEY,
        transport=server,
        limiter=RateLimiter(0.0),
    )
    assert (documents.name, values.name) == ("edinet_documents.csv", "edinet_values.csv")
    assert [row["docID"] for row in _read(documents)] == ["S1000001", "S1000002"]
    assert [(row["docID"], row["value"]) for row in _read(values)] == [("S1000001", "100")]
    assert len(server.queries) == 3


def test_the_collect_filters_accept_a_string(tmp_path: Path) -> None:
    server = _Server(
        {
            DAY: _documents(_document(1), _document(2, edinetCode="E00002")),
            "S1000001": _zip({"a.csv": _tsv(_value("a:Sales", "100"))}),
        }
    )
    documents, values = collect_edinet(
        tmp_path,
        DAY,
        edinet_codes="E00001",
        doc_types="120",
        api_key=KEY,
        transport=server,
        limiter=RateLimiter(0.0),
    )
    assert [row["docID"] for row in _read(documents)] == ["S1000001"]
    assert [(row["docID"], row["value"]) for row in _read(values)] == [("S1000001", "100")]


def test_the_code_list_is_saved(tmp_path: Path) -> None:
    body = _codes(("E00001", "見本"), header=("ＥＤＩＮＥＴコード", "提出者名"))
    path = collect_edinet_codes(
        tmp_path, transport=lambda _url, _timeout: (200, body), limiter=RateLimiter(0.0)
    )
    assert path.name == "edinet_codes.csv"
    assert _read(path) == [{"edinetCode": "E00001", "filerName": "見本"}]
