"""OpenDART 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import io
import json
import urllib.parse
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect import client as collect_client
from automaticrest.collect.client import (
    ApiError,
    ApiLimitExceeded,
    ApiResponseTooLargeError,
    MissingApiKeyError,
    RateLimiter,
    TooManyPagesError,
)
from automaticrest.collect.presets.opendart import (
    KEY_ENV_VAR,
    STATUS_CODES,
    OpenDartClient,
    _int_field,
    _optional_params,
    collect_opendart,
    report_code,
)

TEST_KEY = "test-key-1234567890"
#: 쪽 상한을 살피려고 테스트가 줄여 끼우는 쪽 수.
TWO_PAGES = 2
#: 쪽 수를 넘어서는지 보는 18자리·19자리 숫자 글자.
EIGHTEEN_NINES = "9" * 18
NINETEEN_NINES = "9" * 19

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
    "corp_name_eng": "Ganada Electronics",
    "stock_name": "가나다전자",
    "stock_code": "000001",
    "ceo_nm": "홍길동",
    "corp_cls": "Y",
    "adres": "서울특별시 어딘가",
    "est_dt": "19900301",
}


def _json_response(payload: Mapping[str, Any], status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _zip_response(xml: str, name: str = "CORPCODE.xml") -> tuple[int, bytes]:
    return _zip_bytes_response(xml.encode("utf-8"), name)


def _zip_bytes_response(data: bytes, name: str = "CORPCODE.xml") -> tuple[int, bytes]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, data)
    return 200, buffer.getvalue()


def _list_payload(page_no: int, total_page: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "status": "000",
        "message": "정상",
        "page_no": page_no,
        "page_count": 2,
        "total_count": 5,
        "total_page": total_page,
        "list": rows,
    }


def _disclosure(name: str) -> dict[str, Any]:
    return {
        "corp_cls": "Y",
        "corp_name": name,
        "corp_code": "00000001",
        "stock_code": "000001",
        "report_nm": "사업보고서 (2024.12)",
        "rcept_no": "20250312000123",
        "flr_nm": name,
        "rcept_dt": "20250312",
        "rm": "유",
    }


class FakeTransport:
    """엔드포인트별로 준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Mapping[str, Sequence[tuple[int, bytes]]]) -> None:
        self._responses = {name: list(items) for name, items in responses.items()}
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        endpoint = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        queue = self._responses[endpoint]
        if not queue:
            raise AssertionError(f"준비하지 않은 추가 요청: {endpoint}")
        return queue.pop(0)


def _client(transport: FakeTransport) -> OpenDartClient:
    return OpenDartClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_constants_match_the_official_guide() -> None:
    assert STATUS_CODES["013"] == "조회된 데이타가 없습니다."
    assert STATUS_CODES["020"].startswith("요청 제한")
    assert STATUS_CODES["901"].startswith("사용자 계정의 개인정보")


def test_request_url_carries_the_key_as_crtfc_key() -> None:
    transport = FakeTransport({"company.json": [_json_response(COMPANY_PAYLOAD)]})
    _client(transport).company("00000001")
    assert _query(transport.urls[0])["crtfc_key"] == [TEST_KEY]
    assert urllib.parse.urlsplit(transport.urls[0]).path == "/api/company.json"


def test_client_reads_the_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, TEST_KEY)
    transport = FakeTransport({"company.json": [_json_response(COMPANY_PAYLOAD)]})
    OpenDartClient(transport=transport, limiter=RateLimiter(0.0)).company("00000001")
    assert _query(transport.urls[0])["crtfc_key"] == [TEST_KEY]


def test_client_without_a_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    with pytest.raises(MissingApiKeyError) as info:
        OpenDartClient()
    assert KEY_ENV_VAR in str(info.value)


def test_client_keeps_the_key_out_of_repr_and_str() -> None:
    client = _client(FakeTransport({}))
    assert TEST_KEY not in repr(client)
    assert TEST_KEY not in str(client)


def test_corp_codes_reads_the_zip_xml() -> None:
    transport = FakeTransport({"corpCode.xml": [_zip_response(CORP_XML)]})
    rows = _client(transport).corp_codes()
    assert len(rows) == 2
    assert rows[0]["corp_code"] == "00000001"
    assert rows[0]["corp_name"] == "가나다전자"
    assert rows[0]["corp_eng_name"] == "Ganada Electronics"
    assert rows[1]["corp_name"] == "라마바상사"
    assert rows[1]["stock_code"] == ""


def test_corp_codes_returns_empty_list_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"corpCode.xml": [_json_response(payload)]})
    assert _client(transport).corp_codes() == []


def test_corp_codes_raises_for_a_json_error_body() -> None:
    payload = {"status": "010", "message": "등록되지 않은 키입니다."}
    transport = FakeTransport({"corpCode.xml": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "010"


def test_corp_codes_raises_limit_exceeded_for_a_json_limit_body() -> None:
    payload = {"status": "020", "message": "요청 제한을 초과하였습니다."}
    transport = FakeTransport({"corpCode.xml": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiLimitExceeded):
        client.corp_codes()


def test_corp_codes_reads_an_xml_error_body() -> None:
    xml = "<result><status>010</status><message>등록되지 않은 키입니다.</message></result>"
    transport = FakeTransport({"corpCode.xml": [(200, xml.encode("utf-8"))]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "010"
    assert info.value.message == "등록되지 않은 키입니다."


def test_corp_codes_does_not_parse_a_dtd_error_body() -> None:
    xml = "<!DOCTYPE result><result><status>010</status></result>"
    transport = FakeTransport({"corpCode.xml": [(200, xml.encode("utf-8"))]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "200"


@pytest.mark.parametrize(
    "declaration",
    [
        "<!DOCTYPE result [<!ENTITY x 'y'>]>",
        "<!ENTITY x 'y'>",
    ],
)
def test_corp_codes_rejects_dtd_declarations(declaration: str) -> None:
    xml = f"<?xml version='1.0' encoding='UTF-8'?>{declaration}<result></result>"
    transport = FakeTransport({"corpCode.xml": [_zip_response(xml)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "invalid-xml"


def test_corp_codes_rejects_a_utf16_dtd_declaration() -> None:
    xml = (
        "<?xml version='1.0' encoding='UTF-16'?>"
        "<!DOCTYPE result [<!ENTITY x 'y'>]>"
        "<result><list><corp_code>00000001</corp_code></list></result>"
    )
    transport = FakeTransport({"corpCode.xml": [_zip_bytes_response(xml.encode("utf-16"))]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "invalid-xml"


def test_corp_codes_rejects_a_utf16_dtd_error_body() -> None:
    xml = (
        "<?xml version='1.0' encoding='UTF-16'?>"
        "<!DOCTYPE result [<!ENTITY x 'y'>]>"
        "<result><status>010</status><message>등록되지 않은 키입니다.</message></result>"
    )
    transport = FakeTransport({"corpCode.xml": [(200, xml.encode("utf-16"))]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "200"


def test_corp_codes_rejects_an_oversized_xml() -> None:
    entries = "<list><corp_code>00000001</corp_code></list>" * 200
    xml = f"<result>{entries}</result>"
    transport = FakeTransport({"corpCode.xml": [_zip_response(xml)]})
    client = _client(transport)
    with pytest.raises(ApiResponseTooLargeError):
        client.corp_codes(max_bytes=1024)


def test_corp_codes_rejects_a_broken_zip() -> None:
    transport = FakeTransport({"corpCode.xml": [(200, b"PK broken zip body")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "invalid-zip"


def test_corp_codes_rejects_a_zip_without_xml() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("README.txt", "no xml here")
    transport = FakeTransport({"corpCode.xml": [(200, buffer.getvalue())]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "invalid-zip"


def test_company_returns_the_company_fields_without_status_keys() -> None:
    transport = FakeTransport({"company.json": [_json_response(COMPANY_PAYLOAD)]})
    record = _client(transport).company("00000001")
    assert record["corp_name"] == "가나다전자"
    assert record["ceo_nm"] == "홍길동"
    assert "status" not in record
    assert "message" not in record


def test_company_sends_the_corp_code() -> None:
    transport = FakeTransport({"company.json": [_json_response(COMPANY_PAYLOAD)]})
    _client(transport).company(" 00000001 ")
    assert _query(transport.urls[0])["corp_code"] == ["00000001"]


def test_company_returns_empty_dict_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"company.json": [_json_response(payload)]})
    assert _client(transport).company("00000009") == {}


@pytest.mark.parametrize(
    "payload",
    [
        {"corp_name": "가나다전자"},
        {"status": 0, "message": "정상"},
        {"status": "   ", "message": "정상"},
    ],
)
def test_company_rejects_a_response_without_a_usable_status(
    payload: dict[str, Any],
) -> None:
    transport = FakeTransport({"company.json": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.code == "invalid-response"
    assert info.value.status == 200


def test_company_raises_for_an_unknown_status_code() -> None:
    payload = {"status": "100", "message": "필드의 부적절한 값입니다."}
    transport = FakeTransport({"company.json": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.code == "100"


def test_company_raises_for_an_http_error() -> None:
    transport = FakeTransport({"company.json": [(500, b"<html>server error</html>")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.status == 500


def test_company_raises_for_a_non_json_body_with_http_200() -> None:
    transport = FakeTransport({"company.json": [(200, b"not json")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.code == "invalid-response"


def test_disclosures_collects_every_page() -> None:
    pages = [
        _json_response(_list_payload(1, 3, [_disclosure("가나다전자"), _disclosure("라마바상사")])),
        _json_response(_list_payload(2, 3, [_disclosure("사바아사"), _disclosure("아자차카")])),
        _json_response(_list_payload(3, 3, [_disclosure("타파하가")])),
    ]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(
        corp_code="00000001", bgn_de="20240101", end_de="20241231", page_count=2
    )
    assert len(rows) == 5
    assert len(transport.urls) == 3
    assert [_query(url)["page_no"][0] for url in transport.urls] == ["1", "2", "3"]
    assert [_query(url)["page_count"][0] for url in transport.urls] == ["2", "2", "2"]


def test_disclosures_sends_the_search_arguments() -> None:
    transport = FakeTransport({"list.json": [_json_response(_list_payload(1, 1, []))]})
    _client(transport).disclosures(
        corp_code="00000001", bgn_de="20240101", end_de="20241231", pblntf_ty="A"
    )
    query = _query(transport.urls[0])
    assert query["corp_code"] == ["00000001"]
    assert query["bgn_de"] == ["20240101"]
    assert query["end_de"] == ["20241231"]
    assert query["pblntf_ty"] == ["A"]


def test_disclosures_respects_max_pages() -> None:
    pages = [
        _json_response(_list_payload(1, 3, [_disclosure("가나다전자"), _disclosure("라마바상사")])),
        _json_response(_list_payload(2, 3, [_disclosure("사바아사"), _disclosure("아자차카")])),
    ]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(page_count=2, max_pages=2)
    assert len(rows) == 4
    assert len(transport.urls) == 2


def test_disclosures_returns_empty_list_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    assert _client(transport).disclosures(corp_code="00000009") == []


def test_disclosures_raises_limit_exceeded() -> None:
    payload = {"status": "020", "message": "요청 제한을 초과하였습니다."}
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiLimitExceeded) as info:
        client.disclosures(corp_code="00000001")
    assert info.value.code == "020"


def test_disclosures_raises_for_another_status_code() -> None:
    payload = {"status": "800", "message": "시스템 점검으로 인한 서비스가 중지 중입니다."}
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.disclosures(corp_code="00000001")
    assert info.value.code == "800"


def test_disclosures_rejects_a_page_count_above_the_limit() -> None:
    client = _client(FakeTransport({}))
    with pytest.raises(ValueError):
        client.disclosures(page_count=101)


def test_disclosures_rejects_a_zero_max_pages() -> None:
    client = _client(FakeTransport({}))
    with pytest.raises(ValueError):
        client.disclosures(max_pages=0)


def test_disclosures_reads_a_string_total_page() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "total_page": "2",
        "list": [_disclosure("가나다전자")],
    }
    pages = [_json_response(payload), _json_response(_list_payload(2, 2, []))]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(corp_code="00000001")
    assert len(rows) == 1
    assert len(transport.urls) == 2


def test_int_field_ignores_a_boolean_total_page() -> None:
    assert _int_field({"total_page": True}, "total_page") is None


def test_int_field_reads_only_ascii_digits() -> None:
    assert _int_field({"total_page": "²"}, "total_page") is None
    assert _int_field({"total_page": "2"}, "total_page") == 2
    assert _int_field({"total_page": 2}, "total_page") == 2


def test_disclosures_ignores_a_superscript_total_page() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "total_page": "²",
        "list": [_disclosure("가나다전자")],
    }
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    rows = _client(transport).disclosures(corp_code="00000001")
    assert len(rows) == 1
    assert len(transport.urls) == 1


def test_disclosures_returns_empty_list_without_a_list_field() -> None:
    payload = {"status": "000", "message": "정상", "total_page": 1}
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    assert _client(transport).disclosures(corp_code="00000001") == []


def test_disclosures_skips_entries_that_are_not_objects() -> None:
    payload = {"status": "000", "message": "정상", "total_page": 1, "list": ["값", 1]}
    transport = FakeTransport({"list.json": [_json_response(payload)]})
    assert _client(transport).disclosures(corp_code="00000001") == []


def test_company_raises_for_a_json_body_on_an_http_error() -> None:
    payload = {"status": "900", "message": "정의되지 않은 오류가 발생하였습니다."}
    transport = FakeTransport({"company.json": [_json_response(payload, status=500)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.code == "900"
    assert info.value.status == 500


def test_corp_codes_raises_for_an_unreadable_error_body() -> None:
    transport = FakeTransport({"corpCode.xml": [(500, b"<html>server error</html>")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.status == 500


def test_corp_codes_falls_back_to_the_http_status_for_a_truncated_xml_body() -> None:
    transport = FakeTransport({"corpCode.xml": [(500, b"<result><status>")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "500"
    assert info.value.status == 500


def test_corp_codes_rejects_unparseable_xml() -> None:
    transport = FakeTransport({"corpCode.xml": [_zip_response("<result><list>")]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.corp_codes()
    assert info.value.code == "invalid-xml"


def test_status_message_falls_back_to_the_guide_text() -> None:
    transport = FakeTransport({"company.json": [_json_response({"status": "800"})]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert info.value.message == STATUS_CODES["800"]


def test_financial_statements_sends_the_documented_arguments() -> None:
    account = {"account_nm": "자본총계", "thstrm_amount": "9,999,999,999", "sj_div": "BS"}
    payload = {"status": "000", "message": "정상", "list": [account]}
    transport = FakeTransport({"fnlttSinglAcntAll.json": [_json_response(payload)]})
    rows = _client(transport).financial_statements("00000001", "2024", "11011")
    query = _query(transport.urls[0])
    assert query["corp_code"] == ["00000001"]
    assert query["bsns_year"] == ["2024"]
    assert query["reprt_code"] == ["11011"]
    assert query["fs_div"] == ["CFS"]
    assert rows[0]["account_nm"] == "자본총계"


def test_financial_statements_returns_empty_list_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"fnlttSinglAcntAll.json": [_json_response(payload)]})
    assert _client(transport).financial_statements("00000009", "2024", "11011") == []


def test_financial_statements_rejects_an_unknown_report_code() -> None:
    client = _client(FakeTransport({}))
    with pytest.raises(ValueError):
        client.financial_statements("00000001", "2024", "99999")


def test_financial_statements_rejects_an_unknown_fs_div() -> None:
    client = _client(FakeTransport({}))
    with pytest.raises(ValueError):
        client.financial_statements("00000001", "2024", "11011", "XYZ")


def test_optional_params_drops_blank_values() -> None:
    params = _optional_params(bgn_de="  ", end_de="20241231", pblntf_ty=None)
    assert params == {"end_de": "20241231"}


def test_collect_opendart_skips_a_blank_year(tmp_path: Path) -> None:
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure("가나다전자")]))],
        }
    )
    paths = collect_opendart(
        tmp_path / "out",
        corp_code="00000001",
        bgn_de="20240101",
        end_de="20241231",
        bsns_year="  ",
        api_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert [path.name for path in paths] == ["company.csv", "disclosures.csv"]


def test_collect_opendart_writes_three_csv_files(tmp_path: Path) -> None:
    account = {"account_nm": "자본총계", "thstrm_amount": "9,999,999,999", "sj_div": "BS"}
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure("가나다전자")]))],
            "fnlttSinglAcntAll.json": [
                _json_response({"status": "000", "message": "정상", "list": [account]})
            ],
        }
    )
    paths = collect_opendart(
        tmp_path / "out",
        corp_code="00000001",
        bgn_de="20240101",
        end_de="20241231",
        bsns_year="2024",
        api_key=TEST_KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert [path.name for path in paths] == [
        "company.csv",
        "disclosures.csv",
        "financial_statements.csv",
    ]
    assert all(path.is_file() for path in paths)


def test_collect_opendart_skips_financial_statements_without_a_year(tmp_path: Path) -> None:
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure("가나다전자")]))],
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
    assert [path.name for path in paths] == ["company.csv", "disclosures.csv"]


def test_collect_opendart_writes_the_rows_it_collected(tmp_path: Path) -> None:
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure("가나다전자")]))],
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
    company_text = paths[0].read_text(encoding="utf-8-sig")
    disclosure_text = paths[1].read_text(encoding="utf-8-sig")
    assert "가나다전자" in company_text
    assert "사업보고서 (2024.12)" in disclosure_text


def test_collect_opendart_keeps_the_key_out_of_the_files(tmp_path: Path) -> None:
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(_list_payload(1, 1, [_disclosure("가나다전자")]))],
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
    written = "\n".join(path.read_text(encoding="utf-8-sig") for path in paths)
    assert TEST_KEY not in written
    assert _query(transport.urls[0])["crtfc_key"] == [TEST_KEY]


def test_status_error_message_keeps_the_key_out() -> None:
    payload = {"status": "010", "message": f"등록되지 않은 키입니다: {TEST_KEY}"}
    transport = FakeTransport({"company.json": [_json_response(payload)]})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in repr(info.value)
    assert info.value.message == "등록되지 않은 키입니다: ****"


#: 잘린 JSON 본문 — 같은 오류가 나는지 견주는 기준.
TRUNCATED_JSON_BODY = b'{"a":'
#: 깊게 겹친 JSON — 해석기가 재귀 한도에서 멈춘다.
DEEP_JSON_BODY = b"[" * 100_000
#: 5,000자리 정수 — 파이썬 정수 자릿수 제한(기본 4,300자리)이 켜져 있어야 풀리지 않는다.
HUGE_INT_JSON_BODY = b'{"a": ' + b"1" * 5_000 + b"}"


def _json_error_for(body: bytes) -> ApiError:
    """정해진 본문을 받은 수집기가 낸 `ApiError`를 돌려준다."""
    client = _client(FakeTransport({"company.json": [(200, body)]}))
    with pytest.raises(ApiError) as info:
        client.company("00000001")
    return info.value


def test_a_deep_json_body_gives_the_same_error_as_a_truncated_one() -> None:
    expected = _json_error_for(TRUNCATED_JSON_BODY)
    caught = _json_error_for(DEEP_JSON_BODY)
    assert type(caught) is type(expected)
    assert caught.code == expected.code
    assert caught.message == expected.message


@pytest.mark.usefixtures("int_digit_limit")
def test_a_huge_int_json_body_gives_the_same_error_as_a_truncated_one() -> None:
    expected = _json_error_for(TRUNCATED_JSON_BODY)
    caught = _json_error_for(HUGE_INT_JSON_BODY)
    assert type(caught) is type(expected)
    assert caught.code == expected.code
    assert caught.message == expected.message


def _collect_with_a_failing_disclosure_list(out_dir: Path) -> None:
    """기업 개황은 성공하고 공시 목록이 실패하는 상황으로 `collect_opendart`를 돌린다."""
    payload = {"status": "011", "message": "사용할 수 없는 키입니다."}
    transport = FakeTransport(
        {
            "company.json": [_json_response(COMPANY_PAYLOAD)],
            "list.json": [_json_response(payload)],
        }
    )
    with pytest.raises(ApiError):
        collect_opendart(
            out_dir,
            corp_code="00000001",
            bgn_de="20240101",
            end_de="20241231",
            api_key=TEST_KEY,
            transport=transport,
            limiter=RateLimiter(0.0),
        )


def test_collect_opendart_leaves_no_company_csv_when_disclosures_fail(tmp_path: Path) -> None:
    _collect_with_a_failing_disclosure_list(tmp_path / "out")
    assert not (tmp_path / "out" / "company.csv").exists()


def test_collect_opendart_keeps_an_existing_company_csv_when_disclosures_fail(
    tmp_path: Path,
) -> None:
    existing = tmp_path / "out" / "company.csv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old content")
    _collect_with_a_failing_disclosure_list(tmp_path / "out")
    assert existing.read_bytes() == b"old content"


def test_disclosures_collects_two_pages_under_the_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(collect_client, "MAX_PAGES", TWO_PAGES)
    pages = [
        _json_response(_list_payload(1, TWO_PAGES, [_disclosure("가나다전자")])),
        _json_response(_list_payload(2, TWO_PAGES, [_disclosure("라마바상사")])),
    ]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(page_count=1)
    assert len(rows) == 2
    assert len(transport.urls) == 2


def test_disclosures_raise_when_the_page_limit_leaves_pages_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(collect_client, "MAX_PAGES", TWO_PAGES)
    pages = [_json_response(_list_payload(1, 3, [_disclosure("가나다전자")]))]
    transport = FakeTransport({"list.json": pages})
    client = _client(transport)
    with pytest.raises(TooManyPagesError):
        client.disclosures(page_count=1)
    assert len(transport.urls) == 1


def test_a_user_page_cap_under_the_limit_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(collect_client, "MAX_PAGES", TWO_PAGES)
    pages = [
        _json_response(_list_payload(1, 3, [_disclosure("가나다전자")])),
        _json_response(_list_payload(2, 3, [_disclosure("라마바상사")])),
    ]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(page_count=1, max_pages=TWO_PAGES)
    assert len(rows) == 2
    assert len(transport.urls) == 2


def test_a_page_number_that_does_not_match_is_invalid_response() -> None:
    pages = [
        _json_response(_list_payload(1, 3, [_disclosure("가나다전자")])),
        _json_response(_list_payload(1, 3, [_disclosure("라마바상사")])),
    ]
    transport = FakeTransport({"list.json": pages})
    client = _client(transport)
    with pytest.raises(ApiError) as info:
        client.disclosures(page_count=1)
    assert info.value.code == "invalid-response"
    assert "page_no" in str(info.value)
    assert len(transport.urls) == 2


def test_a_page_number_on_an_empty_page_is_ignored() -> None:
    pages = [
        _json_response(_list_payload(1, TWO_PAGES, [_disclosure("가나다전자")])),
        _json_response(_list_payload(9, TWO_PAGES, [])),
    ]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(page_count=1)
    assert len(rows) == 1
    assert len(transport.urls) == 2


def _long_total_payload(total_page: object) -> dict[str, Any]:
    """긴 숫자 글자를 `total_page`에 실은 공시검색 한 쪽 응답."""
    return {
        "status": "000",
        "message": "정상",
        "page_no": 1,
        "page_count": 1,
        "total_count": 1,
        "total_page": total_page,
        "list": [_disclosure("가나다전자")],
    }


def test_a_nineteen_digit_total_page_stops_after_the_first_page() -> None:
    pages = [_json_response(_long_total_payload(NINETEEN_NINES))]
    transport = FakeTransport({"list.json": pages})
    rows = _client(transport).disclosures(page_count=1)
    assert len(rows) == 1
    assert len(transport.urls) == 1


def test_an_eighteen_digit_total_page_raises_too_many_pages() -> None:
    pages = [_json_response(_long_total_payload(EIGHTEEN_NINES))]
    transport = FakeTransport({"list.json": pages})
    client = _client(transport)
    with pytest.raises(TooManyPagesError):
        client.disclosures(page_count=1)


XBRL_ZIP = _zip_bytes_response("<xbrl><item>원본 값</item></xbrl>".encode(), "sample.xml")[1]


def test_xbrl_file_returns_the_zip_exactly_as_it_came() -> None:
    payload = f"<xbrl><key>{TEST_KEY}</key></xbrl>".encode()
    raw_zip = _zip_bytes_response(payload, "values.xml")[1]
    transport = FakeTransport({"fnlttXbrl.xml": [(200, raw_zip)]})
    result = _client(transport).xbrl_file("20250312000123", "11013")
    assert result == raw_zip
    assert urllib.parse.urlsplit(transport.urls[0]).path == "/api/fnlttXbrl.xml"
    query = _query(transport.urls[0])
    assert query["rcept_no"] == ["20250312000123"]
    assert query["reprt_code"] == ["11013"]
    assert query["crtfc_key"] == [TEST_KEY]


@pytest.mark.parametrize(
    "body",
    [
        _json_response({"status": "013", "message": "조회된 데이타가 없습니다."})[1],
        _json_response({"status": "014", "message": "파일이 존재하지 않습니다."})[1],
        (
            "<result><status>013</status><message>조회된 데이타가 없습니다.</message></result>"
        ).encode(),
        (
            "<result><status>014</status><message>파일이 존재하지 않습니다.</message></result>"
        ).encode(),
    ],
)
def test_xbrl_file_returns_none_when_the_file_is_not_there(body: bytes) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(200, body)]})
    assert _client(transport).xbrl_file("20250312000123", "11011") is None


@pytest.mark.parametrize(
    "body",
    [
        _json_response({"status": "010", "message": f"등록되지 않은 키: {TEST_KEY}"})[1],
        f"<result><status>010</status><message>키 오류 {TEST_KEY}</message></result>".encode(),
    ],
)
def test_xbrl_file_raises_and_masks_the_key_in_errors(body: bytes) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(200, body)]})
    with pytest.raises(ApiError) as info:
        _client(transport).xbrl_file("20250312000123", "11011")
    assert info.value.code == "010"
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in repr(info.value)
    assert TEST_KEY not in info.value.message


@pytest.mark.parametrize(
    "body",
    [
        _json_response({"status": "020", "message": "요청 제한"}),
        (200, "<result><status>020</status><message>요청 제한</message></result>".encode()),
    ],
)
def test_xbrl_file_raises_limit_exceeded_for_020(
    body: tuple[int, bytes],
) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [body]})
    with pytest.raises(ApiLimitExceeded) as info:
        _client(transport).xbrl_file("20250312000123", "11011")
    assert info.value.code == "020"


@pytest.mark.parametrize(
    "body",
    [
        XBRL_ZIP,
        _json_response({"status": "013", "message": "없음"})[1],
        "<html>오류</html>".encode(),
    ],
)
def test_xbrl_file_never_returns_a_file_on_an_http_error(body: bytes) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(500, body)]})
    with pytest.raises(ApiError) as info:
        _client(transport).xbrl_file("20250312000123", "11011")
    assert info.value.status == 500


@pytest.mark.parametrize(
    "body",
    [XBRL_ZIP[: len(XBRL_ZIP) // 2], XBRL_ZIP[:-10], b"PK broken zip"],
)
def test_xbrl_file_rejects_a_cut_or_broken_zip(body: bytes) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(200, body)]})
    with pytest.raises(ApiError):
        _client(transport).xbrl_file("20250312000123", "11011")


def _patched_zip(flags: int, method: int) -> bytes:
    """ZIP의 두 머리글에 있는 표시와 압축 방법을 바꾼다."""
    body = bytearray(XBRL_ZIP)
    central = body.rfind(b"PK\x01\x02")
    for at in (6, central + 8):
        body[at : at + 2] = flags.to_bytes(2, "little")
        body[at + 2 : at + 4] = method.to_bytes(2, "little")
    return bytes(body)


@pytest.mark.parametrize("body", [_patched_zip(1, 0), _patched_zip(0, 97)])
def test_xbrl_file_rejects_a_locked_zip_or_an_unknown_compression(body: bytes) -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(200, body)]})
    with pytest.raises(ApiError, match="온전하지 않습니다") as info:
        _client(transport).xbrl_file("20250312000123", "11011")
    assert info.value.code == "invalid-zip"


def test_xbrl_file_rejects_an_unreadable_body_with_http_200() -> None:
    transport = FakeTransport({"fnlttXbrl.xml": [(200, b"<html>not a zip</html>")]})
    with pytest.raises(ApiError):
        _client(transport).xbrl_file("20250312000123", "11011")


@pytest.mark.parametrize(
    ("rcept_no", "reprt_code"),
    [
        ("123", "11011"),
        ("2025031200012", "11011"),
        ("202503120001234", "11011"),
        ("2025031200012a", "11011"),
        (
            "\uff12\uff10\uff12\uff15\uff10\uff13\uff11\uff12\uff10\uff10\uff10\uff11\uff12\uff13",
            "11011",
        ),
        ("", "11011"),
        ("20250312000123", "99999"),
        ("20250312000123", ""),
        (TEST_KEY, "11011"),
    ],
)
def test_xbrl_file_rejects_wrong_arguments_before_sending(rcept_no: str, reprt_code: str) -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).xbrl_file(rcept_no, reprt_code)
    assert transport.urls == []
    assert TEST_KEY not in str(info.value)


def test_xbrl_taxonomy_returns_rows_and_adds_sj_div_when_missing() -> None:
    rows = [
        {"account_nm": "자산", "sj_div": "BS1", "label_ko": "자산 총계"},
        {"account_nm": f"부채 {TEST_KEY}", "label_ko": "부채 총계"},
    ]
    payload = {"status": "000", "message": "정상", "list": rows}
    transport = FakeTransport({"xbrlTaxonomy.json": [_json_response(payload)]})
    result = _client(transport).xbrl_taxonomy("BS1")
    assert urllib.parse.urlsplit(transport.urls[0]).path == "/api/xbrlTaxonomy.json"
    assert _query(transport.urls[0])["sj_div"] == ["BS1"]
    assert _query(transport.urls[0])["crtfc_key"] == [TEST_KEY]
    assert result[0] == rows[0]
    assert result[1]["sj_div"] == "BS1"
    assert result[1]["label_ko"] == "부채 총계"
    assert TEST_KEY not in result[1]["account_nm"]


def test_xbrl_taxonomy_returns_empty_list_for_013() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"xbrlTaxonomy.json": [_json_response(payload)]})
    assert _client(transport).xbrl_taxonomy("BS1") == []


def test_xbrl_taxonomy_raises_limit_exceeded_and_masks_errors() -> None:
    transport = FakeTransport(
        {
            "xbrlTaxonomy.json": [
                _json_response({"status": "020", "message": f"제한 {TEST_KEY}"}),
                _json_response({"status": "100", "message": f"오류 {TEST_KEY}"}),
            ]
        }
    )
    client = _client(transport)
    with pytest.raises(ApiLimitExceeded) as limit_info:
        client.xbrl_taxonomy("BS1")
    assert TEST_KEY not in str(limit_info.value)
    with pytest.raises(ApiError) as error_info:
        client.xbrl_taxonomy("BS1")
    assert error_info.value.code == "100"
    assert TEST_KEY not in str(error_info.value)


@pytest.mark.parametrize("sj_div", ["bs1", "BS", "BS12", "1BS", "B-1", "", "B\uff11"])
def test_xbrl_taxonomy_rejects_wrong_sj_div_before_sending(sj_div: str) -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).xbrl_taxonomy(sj_div)
    assert transport.urls == []
    if sj_div:
        assert sj_div not in str(info.value)


@pytest.mark.parametrize(
    ("report_nm", "fiscal_month", "expected"),
    [
        ("사업보고서 (2025.12)", "12", "11011"),
        ("반기보고서 (2025.06)", "12", "11012"),
        ("  사업보고서 (2025.12)   ", "12", "11011"),
        ("[기재정정]반기보고서 (2025.06)", "12", "11012"),
        ("분기보고서 (2025.03)", "12", "11013"),
        ("[기재정정]분기보고서 (2025.09)", "12", "11014"),
        ("분기보고서 (2025.06)", "3", "11013"),
        ("분기보고서 (2025.12)", "3", "11014"),
    ],
)
def test_report_code_matches_names_and_examples(
    report_nm: str, fiscal_month: str, expected: str
) -> None:
    assert report_code(report_nm, fiscal_month) == expected


@pytest.mark.parametrize("fy_month", range(1, 13))
def test_report_code_quarterly_for_all_twelve_fiscal_months(fy_month: int) -> None:
    q1 = (fy_month - 1 + 3) % 12 + 1
    q3 = (fy_month - 1 + 9) % 12 + 1
    half = (fy_month - 1 + 6) % 12 + 1
    fiscal_month = str(fy_month)
    assert report_code(f"분기보고서 (2025.{q1:02d})", fiscal_month) == "11013"
    assert report_code(f"[기재정정]분기보고서 (2025.{q3:02d})", fiscal_month) == "11014"
    with pytest.raises(ValueError):
        report_code(f"분기보고서 (2025.{half:02d})", fiscal_month)


@pytest.mark.parametrize(
    ("report_nm", "fiscal_month"),
    [
        ("감사보고서 (2025.12)", "12"),
        ("분기보고서", "12"),
        ("사업보고서 (2025.13)", "12"),
        ("사업보고서 (2025.00)", "12"),
        ("사업보고서 (25.12)", "12"),
        ("", "12"),
        ("분기보고서 (2025.09)", "3"),
        ("분기보고서 (2025.03)", "3"),
        ("사업보고서 (2025.12)", "0"),
        ("사업보고서 (2025.12)", "13"),
        ("사업보고서 (2025.12)", ""),
        ("사업보고서 (2025.12)", "abc"),
    ],
)
def test_report_code_rejects_wrong_inputs(report_nm: str, fiscal_month: str) -> None:
    with pytest.raises(ValueError) as info:
        report_code(report_nm, fiscal_month)
    if report_nm:
        assert report_nm not in str(info.value)
