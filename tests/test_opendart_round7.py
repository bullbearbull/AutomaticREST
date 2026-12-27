"""OpenDART 프리셋 7차 회귀 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import io
import json
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.opendart import OpenDartClient, _rows, collect_opendart

TEST_KEY = "test-key-1234567890"

CORP_XML = (
    "<result>"
    "<list><corp_code>00000001</corp_code><corp_name>가나다전자</corp_name>"
    "<corp_eng_name>Ganada Electronics</corp_eng_name><stock_code>000001</stock_code>"
    "<modify_date>20240102</modify_date></list>"
    "<list><corp_code>00000002</corp_code><corp_name>라마바상사</corp_name>"
    "<corp_eng_name>Ramaba Trading</corp_eng_name><stock_code> </stock_code>"
    "<modify_date>20231231</modify_date></list>"
    "</result>"
)

COMPANY_PAYLOAD: dict[str, Any] = {
    "status": "000",
    "message": "정상",
    "corp_code": "00000001",
    "corp_name": "가나다전자",
}


class FakeTransport:
    """엔드포인트별로 준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Mapping[str, Sequence[tuple[int, bytes]]]) -> None:
        self._responses = {name: list(items) for name, items in responses.items()}
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del timeout
        self.urls.append(url)
        endpoint = url.rsplit("/api/", 1)[-1].split("?", 1)[0]
        queue = self._responses[endpoint]
        if not queue:
            raise AssertionError(f"준비하지 않은 추가 요청: {endpoint}")
        return queue.pop(0)


def _json_response(payload: Mapping[str, Any], status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _client(transport: FakeTransport) -> OpenDartClient:
    return OpenDartClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _disclosure(rcept_no: str = "20250312000123") -> dict[str, Any]:
    return {
        "corp_code": "00000001",
        "corp_name": "가나다전자",
        "report_nm": "사업보고서 (2024.12)",
        "rcept_no": rcept_no,
    }


def _list_payload(page_no: int, total_page: int, rows: object) -> dict[str, Any]:
    return {
        "status": "000",
        "message": "정상",
        "page_no": page_no,
        "page_count": 100,
        "total_count": 1,
        "total_page": total_page,
        "list": rows,
    }


def test_an_empty_list_object_is_not_a_row() -> None:
    """`list`가 빈 객체면 행이 아니라 받을 행이 없다."""
    assert _rows({"status": "000", "list": {}}) == []


def test_an_empty_object_inside_a_list_is_not_a_row() -> None:
    """`list` 안에 섞인 빈 객체도 행으로 받지 않는다."""
    row = _disclosure()
    assert _rows({"status": "000", "list": [{}, row]}) == [row]


def test_disclosures_returns_nothing_for_an_empty_list_object() -> None:
    payload = _list_payload(1, 1, {})
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    assert _client(transport).disclosures(corp_code="00000001") == []


def test_disclosures_does_not_add_a_blank_row_from_an_empty_last_page() -> None:
    pages = [
        _json_response(_list_payload(1, 2, [_disclosure()])),
        _json_response(_list_payload(2, 2, {})),
    ]
    transport = FakeTransport({"list.json": pages})
    assert _client(transport).disclosures(corp_code="00000001") == [_disclosure()]
    assert len(transport.urls) == 2


def test_financial_statements_returns_nothing_for_an_empty_list_object() -> None:
    payload = {"status": "000", "message": "정상", "list": {}}
    transport = FakeTransport({"fnlttSinglAcntAll.json": [_json_response(payload)]})
    client = _client(transport)
    assert client.financial_statements("00000001", "2024", "11011") == []


def test_xbrl_taxonomy_returns_nothing_for_an_empty_list_object() -> None:
    payload = {"status": "000", "message": "정상", "list": {}}
    transport = FakeTransport({"xbrlTaxonomy.json": [_json_response(payload)]})
    assert _client(transport).xbrl_taxonomy("BS1") == []


def test_collect_opendart_writes_no_blank_disclosure_row(tmp_path: Path) -> None:
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, {}))],
        }
    )
    paths = collect_opendart(
        tmp_path / "out",
        corp_code="00000001",
        bgn_de="20240101",
        end_de="20241231",
        api_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert paths[1].read_text(encoding="utf-8-sig") == ""


def _zip_bytes(xml: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("CORPCODE.xml", xml)
    return buffer.getvalue()


def _corrupted_zip(xml: str) -> tuple[int, bytes]:
    """압축된 데이터 한 바이트를 뒤집어 압축 해제가 깨지는 ZIP을 만든다."""
    body = _zip_bytes(xml)
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        info = archive.infolist()[0]
    start = info.header_offset + 30 + len(info.filename.encode())
    for at in range(start, start + info.compress_size):
        damaged = bytearray(body)
        damaged[at] ^= 0xFF
        try:
            with zipfile.ZipFile(io.BytesIO(bytes(damaged))) as probe:
                probe.read(probe.infolist()[0])
        except zlib.error:
            return 200, bytes(damaged)
    raise AssertionError("압축이 깨지는 ZIP을 만들지 못했습니다.")


def _patched_zip(xml: str, flags: int, method: int) -> tuple[int, bytes]:
    """ZIP의 두 머리글에 있는 표시와 압축 방법을 바꾼다."""
    body = bytearray(_zip_bytes(xml))
    central = body.rfind(b"PK\x01\x02")
    for at in (6, central + 8):
        body[at : at + 2] = flags.to_bytes(2, "little")
        body[at + 2 : at + 4] = method.to_bytes(2, "little")
    return 200, bytes(body)


def test_corp_codes_reports_a_damaged_zip_body_as_invalid_zip() -> None:
    """압축이 깨진 고유번호 ZIP은 해석할 수 없는 오류로 나와야 한다."""
    transport = FakeTransport({"corpCode.xml": [_corrupted_zip(CORP_XML)]})
    with pytest.raises(ApiError) as info:
        _client(transport).corp_codes()
    assert info.value.code == "invalid-zip"


@pytest.mark.parametrize(("flags", "method"), [(1, 0), (0, 97)])
def test_corp_codes_reports_a_locked_or_unknown_zip_as_invalid_zip(flags: int, method: int) -> None:
    """암호가 걸렸거나 압축 방법을 모르는 고유번호 ZIP도 같은 오류여야 한다."""
    transport = FakeTransport({"corpCode.xml": [_patched_zip(CORP_XML, flags, method)]})
    with pytest.raises(ApiError) as info:
        _client(transport).corp_codes()
    assert info.value.code == "invalid-zip"


@pytest.mark.parametrize(
    "given",
    [
        {"bgn_de": 20240101},
        {"end_de": 20240131},
        {"corp_code": 126380},
        {"pblntf_ty": 1},
    ],
)
def test_disclosures_refuses_search_conditions_that_are_not_text(given: dict[str, Any]) -> None:
    """검색 조건에 글이 아닌 값이 오면 요청을 보내기 전에 ValueError다."""
    transport = FakeTransport({})
    with pytest.raises(ValueError):
        _client(transport).disclosures(**given)
    assert transport.urls == []


def test_collect_opendart_refuses_a_numeric_year(tmp_path: Path) -> None:
    """사업연도에 글이 아닌 값이 오면 요청을 보내기 전에 ValueError다."""
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure()]))],
        }
    )
    with pytest.raises(ValueError):
        collect_opendart(
            tmp_path / "out",
            corp_code="00000001",
            bgn_de="20240101",
            end_de="20241231",
            bsns_year=2024,  # type: ignore[arg-type]
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
    assert list(tmp_path.iterdir()) == []
