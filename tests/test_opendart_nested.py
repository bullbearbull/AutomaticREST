"""OpenDART 묶음 응답 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from automaticrest.catalog import CATALOG
from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets import opendart, opendart_nested
from automaticrest.collect.presets.opendart_nested import OpenDartNestedClient

TEST_KEY = "test-key-1234567890"
CORP_CODE = "00000001"
RCEPT_NO = "20250312000123"


class FakeTransport:
    """엔드포인트별로 준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Mapping[str, Sequence[tuple[int, bytes]]]) -> None:
        self._responses = {name: list(items) for name, items in responses.items()}
        self.urls: list[str] = []

    def __call__(
        self, url: str, timeout: float, headers: Mapping[str, str] | None = None
    ) -> tuple[int, bytes]:
        del timeout, headers
        self.urls.append(url)
        endpoint = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        queue = self._responses[endpoint]
        if not queue:
            raise AssertionError(f"준비하지 않은 추가 요청: {endpoint}")
        return queue.pop(0)


def _json_response(payload: Mapping[str, Any]) -> tuple[int, bytes]:
    return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _client(transport: FakeTransport) -> OpenDartNestedClient:
    return OpenDartNestedClient(TEST_KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _row(**fields: str) -> dict[str, str]:
    """증권신고서 그룹 행마다 늘 있는 네 칸에 시험용 값을 더한다."""
    return {
        "rcept_no": RCEPT_NO,
        "corp_cls": "Y",
        "corp_code": CORP_CODE,
        "corp_name": "가나다전자",
        **fields,
    }


def _estk_payload() -> dict[str, Any]:
    """estkRs의 가이드 모양을 본뜬 가짜 답 — 그룹 넷, 그중 둘은 행이 둘이다."""
    return {
        "status": "000",
        "message": "정상",
        "group": [
            {
                "title": "일반사항",
                "list": [
                    _row(
                        sbd="20250320",
                        pymd="20250321",
                        sband="20250310",
                        asand="20250325",
                        asstd="20250324",
                        exstk="보통주",
                        exprc="9,999,999,999",
                        expd="2025-03-20 ~ 2025-03-21",
                        rpt_rcpn="20250301000456",
                    )
                ],
            },
            {
                "title": "증권의종류",
                "list": [
                    _row(
                        stksen="보통주",
                        stkcnt="1,000,000",
                        fv="100",
                        slprc="9,999,999,999",
                        slta="9,999,999,999",
                        slmthn="일반공모",
                    ),
                    _row(
                        stksen="우선주",
                        stkcnt="200,000",
                        fv="100",
                        slprc="9,999,999,999",
                        slta="9,999,999,999",
                        slmthn="일반공모",
                    ),
                ],
            },
            {
                "title": "인수인정보",
                "list": [
                    _row(
                        actsen="증권회사",
                        actnmn="라마바증권",
                        stksen="보통주",
                        udtcnt="1,000,000",
                        udtamt="9,999,999,999",
                        udtprc="인수대가",
                        udtmth="총액인수",
                    )
                ],
            },
            {
                "title": "자금의사용목적",
                "list": [_row(se="시설자금", amt="9,999,999,999")],
            },
        ],
    }


def _entry(kind: str, remark: str) -> dict[str, str]:
    """보수 보고서 사람 하나에 딸린 겹친 항목 하나를 가짜 값으로 채운다."""
    return {
        "stk_bsd_pd_mendng_totamt_knd": kind,
        "stk_bsd_pd_mendng_totamt_qty": "1,000",
        "stk_bsd_pd_mendng_totamt_amt": "9,999,999,999",
        "stk_opt_exrcsbl_qty": "100",
        "stk_opt_unexrcsbl_qty": "50",
        "stk_opt_exrc_pr": "9,999,999,999",
        "stk_opt_rmn_blce": "9,999,999,999",
        "othr_stk_bsd_cmpn_unpyd_qty": "10",
        "othr_stk_bsd_cmpn_mkt_vl": "9,999,999,999",
        "rm": remark,
    }


def _pay_payload() -> dict[str, Any]:
    """보수 보고서 Ver 2.0의 가이드 모양을 본뜬 가짜 답 — 사람 둘, 첫째는 겹친 항목 둘이다."""
    return {
        "status": "000",
        "message": "정상",
        "rcept_no": RCEPT_NO,
        "corp_cls": "Y",
        "corp_code": CORP_CODE,
        "corp_name": "가나다전자",
        "stlm_dt": "2025-12-31",
        "group": [
            {
                "nm": "나다라",
                "fscl_year": "당기",
                "ofcps": "대표이사",
                "mendng_totamt": "9,999,999,999",
                "list": [_entry("주식선택권", "첫째"), _entry("주식보상", "둘째")],
            },
            {
                "nm": "사아자",
                "fscl_year": "전기",
                "ofcps": "감사",
                "mendng_totamt": "9,999,999,999",
                "list": [],
            },
        ],
    }


def test_registration_sends_the_documented_arguments() -> None:
    transport = FakeTransport({"estkRs.json": [_json_response(_estk_payload())]})
    _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    parts = urllib.parse.urlsplit(transport.urls[0])
    assert parts.path == "/api/estkRs.json"
    query = _query(transport.urls[0])
    assert query["crtfc_key"] == [TEST_KEY]
    assert query["corp_code"] == [CORP_CODE]
    assert query["bgn_de"] == ["20240101"]
    assert query["end_de"] == ["20241231"]


def test_registration_keeps_every_group_with_its_title() -> None:
    transport = FakeTransport({"estkRs.json": [_json_response(_estk_payload())]})
    rows = _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert [row["title"] for row in rows] == [
        "일반사항",
        "증권의종류",
        "증권의종류",
        "인수인정보",
        "자금의사용목적",
    ]
    assert rows[0]["exstk"] == "보통주"
    assert "stksen" not in rows[0]
    assert [row["stksen"] for row in rows[1:3]] == ["보통주", "우선주"]
    assert rows[3]["actnmn"] == "라마바증권"
    assert rows[4]["se"] == "시설자금"
    assert [row["rcept_no"] for row in rows] == [RCEPT_NO] * 5
    assert all(not isinstance(value, (dict, list)) for row in rows for value in row.values())


def test_registration_group_returns_only_that_group() -> None:
    transport = FakeTransport({"estkRs.json": [_json_response(_estk_payload())]})
    rows = _client(transport).registration_group(
        "estkRs", "증권의종류", CORP_CODE, "20240101", "20241231"
    )
    assert [row["stksen"] for row in rows] == ["보통주", "우선주"]
    assert {row["title"] for row in rows} == {"증권의종류"}


def test_registration_group_is_empty_when_the_group_is_missing() -> None:
    transport = FakeTransport({"estkRs.json": [_json_response(_estk_payload())]})
    rows = _client(transport).registration_group(
        "estkRs", "일반청약자환매청구권", CORP_CODE, "20240101", "20241231"
    )
    assert rows == []


def test_registration_returns_empty_list_without_a_group() -> None:
    payload = {"status": "000", "message": "정상"}
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    assert _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231") == []


def test_registration_accepts_a_single_group_object_and_a_single_row_object() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "group": {"title": "일반사항", "list": {"rcept_no": RCEPT_NO, "corp_code": CORP_CODE}},
    }
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    rows = _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert rows == [{"rcept_no": RCEPT_NO, "corp_code": CORP_CODE, "title": "일반사항"}]


def test_registration_skips_entries_that_are_not_objects() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "group": [
            {"title": "일반사항", "list": ["글자", 1, {"rcept_no": RCEPT_NO}]},
            "그룹이 아닌 것",
            {"title": "목록이 없는 그룹"},
        ],
    }
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    rows = _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert rows == [{"rcept_no": RCEPT_NO, "title": "일반사항"}]


def test_registration_skips_an_empty_object_inside_a_list() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "group": [{}, {"title": "일반사항", "list": [{}, {"rcept_no": RCEPT_NO}]}],
    }
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    rows = _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert rows == [{"rcept_no": RCEPT_NO, "title": "일반사항"}]


def test_registration_returns_empty_list_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    assert _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231") == []


def test_registration_raises_for_an_error_status() -> None:
    payload = {"status": "010", "message": "등록되지 않은 키입니다."}
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    with pytest.raises(ApiError) as info:
        _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert info.value.code == "010"


def test_registration_raises_limit_exceeded_for_020() -> None:
    payload = {"status": "020", "message": "요청 제한을 초과하였습니다."}
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    with pytest.raises(ApiLimitExceeded):
        _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")


def test_registration_rejects_an_unknown_api_name_before_sending() -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).registration("secret-api", CORP_CODE, "20240101", "20241231")
    assert "secret-api" not in str(info.value)
    assert transport.urls == []


def test_registration_masks_the_key_in_rows() -> None:
    payload = _estk_payload()
    payload["group"][0]["list"][0]["rpt_rcpn"] = f"접수 {TEST_KEY}"
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    rows = _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    shown = json.dumps(rows, ensure_ascii=False)
    assert TEST_KEY not in shown
    assert "****" in shown


def test_registration_keeps_the_key_out_of_error_messages() -> None:
    payload = {"status": "010", "message": f"등록되지 않은 키입니다: {TEST_KEY}"}
    transport = FakeTransport({"estkRs.json": [_json_response(payload)]})
    with pytest.raises(ApiError) as info:
        _client(transport).registration("estkRs", CORP_CODE, "20240101", "20241231")
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in repr(info.value)
    assert "****" in info.value.message


def test_pay_sends_the_documented_arguments() -> None:
    transport = FakeTransport({"hmvAuditIndvdlBySttusV2.json": [_json_response(_pay_payload())]})
    _client(transport).pay("hmvAuditIndvdlBySttusV2", CORP_CODE, "2026", "11011")
    parts = urllib.parse.urlsplit(transport.urls[0])
    assert parts.path == "/api/hmvAuditIndvdlBySttusV2.json"
    query = _query(transport.urls[0])
    assert query["crtfc_key"] == [TEST_KEY]
    assert query["corp_code"] == [CORP_CODE]
    assert query["bsns_year"] == ["2026"]
    assert query["reprt_code"] == ["11011"]


def test_pay_repeats_a_person_for_each_nested_entry() -> None:
    transport = FakeTransport({"hmvAuditIndvdlBySttusV2.json": [_json_response(_pay_payload())]})
    rows = _client(transport).pay("hmvAuditIndvdlBySttusV2", CORP_CODE, "2026", "11011")
    assert [row["nm"] for row in rows] == ["나다라", "나다라", "사아자"]
    assert [row["fscl_year"] for row in rows] == ["당기", "당기", "전기"]
    assert [row.get("stk_bsd_pd_mendng_totamt_knd") for row in rows] == [
        "주식선택권",
        "주식보상",
        None,
    ]
    assert [row.get("rm") for row in rows] == ["첫째", "둘째", None]
    for row in rows:
        assert row["rcept_no"] == RCEPT_NO
        assert row["corp_cls"] == "Y"
        assert row["corp_code"] == CORP_CODE
        assert row["corp_name"] == "가나다전자"
        assert row["stlm_dt"] == "2025-12-31"
        assert row["mendng_totamt"] == "9,999,999,999"
    assert rows[2]["ofcps"] == "감사"
    assert all("list" not in row for row in rows)
    assert all(not isinstance(value, (dict, list)) for row in rows for value in row.values())


def test_pay_gives_one_row_when_the_nested_list_is_missing() -> None:
    payload = _pay_payload()
    del payload["group"][1]["list"]
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    rows = _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011")
    assert [row["nm"] for row in rows] == ["나다라", "나다라", "사아자"]
    assert rows[2]["fscl_year"] == "전기"
    assert "rm" not in rows[2]


def test_pay_accepts_a_single_person_object_and_a_single_entry_object() -> None:
    payload = {
        "status": "000",
        "message": "정상",
        "rcept_no": RCEPT_NO,
        "corp_code": CORP_CODE,
        "group": {
            "nm": "나다라",
            "fscl_year": "당기",
            "list": {"stk_bsd_pd_mendng_totamt_knd": "주식선택권", "rm": "하나"},
        },
    }
    transport = FakeTransport({"hmvAuditIndvdlBySttusV2.json": [_json_response(payload)]})
    rows = _client(transport).pay("hmvAuditIndvdlBySttusV2", CORP_CODE, "2026", "11011")
    assert rows == [
        {
            "rcept_no": RCEPT_NO,
            "corp_code": CORP_CODE,
            "nm": "나다라",
            "fscl_year": "당기",
            "stk_bsd_pd_mendng_totamt_knd": "주식선택권",
            "rm": "하나",
        }
    ]


def test_pay_returns_empty_list_when_no_data() -> None:
    payload = {"status": "013", "message": "조회된 데이타가 없습니다."}
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    assert _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011") == []


def test_pay_returns_empty_list_without_a_group() -> None:
    payload = {"status": "000", "message": "정상", "corp_code": CORP_CODE}
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    assert _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011") == []


def test_pay_raises_for_an_error_status() -> None:
    payload = {"status": "010", "message": "등록되지 않은 키입니다."}
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    with pytest.raises(ApiError) as info:
        _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011")
    assert info.value.code == "010"


def test_pay_raises_limit_exceeded_for_020() -> None:
    payload = {"status": "020", "message": "요청 제한을 초과하였습니다."}
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    with pytest.raises(ApiLimitExceeded):
        _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011")


def test_pay_rejects_an_unknown_report_code_before_sending() -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).pay("hmvAuditIndvdlBySttusV2", CORP_CODE, "2026", "99999")
    assert "99999" not in str(info.value)
    assert transport.urls == []


def test_pay_rejects_an_unknown_api_name_before_sending() -> None:
    transport = FakeTransport({})
    with pytest.raises(ValueError) as info:
        _client(transport).pay("secret-api", CORP_CODE, "2026", "11011")
    assert "secret-api" not in str(info.value)
    assert transport.urls == []


def test_pay_masks_the_key_in_rows() -> None:
    payload = _pay_payload()
    payload["group"][0]["list"][0]["rm"] = f"비고 {TEST_KEY}"
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    rows = _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011")
    shown = json.dumps(rows, ensure_ascii=False)
    assert TEST_KEY not in shown
    assert "****" in shown


def test_pay_keeps_the_key_out_of_error_messages() -> None:
    payload = {"status": "010", "message": f"등록되지 않은 키입니다: {TEST_KEY}"}
    transport = FakeTransport({"indvdlByPayV2.json": [_json_response(payload)]})
    with pytest.raises(ApiError) as info:
        _client(transport).pay("indvdlByPayV2", CORP_CODE, "2026", "11011")
    assert TEST_KEY not in str(info.value)
    assert TEST_KEY not in repr(info.value)
    assert "****" in info.value.message


def test_catalog_registers_a_dataset_for_every_registration_group() -> None:
    datasets = [
        group.dataset for api in opendart_nested.REGISTRATION_APIS.values() for group in api.groups
    ]
    assert len(datasets) == 24
    assert len(set(datasets)) == len(datasets)
    for name in datasets:
        found = CATALOG[name]
        assert found.dataset.connection == opendart.SERVICE
        assert found.dataset.key == ("corp_code", "rcept_no")
        assert found.dataset.unique is False


def test_catalog_registers_both_pay_report_datasets() -> None:
    for api in opendart_nested.PAY_APIS.values():
        found = CATALOG[api.dataset]
        assert found.dataset.connection == opendart.SERVICE
        assert found.dataset.key == ("corp_code", "bsns_year", "reprt_code")
        assert found.dataset.unique is False


def test_the_registration_plan_makes_one_piece_per_company() -> None:
    plan = CATALOG["opendart_registration_equity_general"].plan(
        {
            "corp_codes": [CORP_CODE, "00000002", CORP_CODE],
            "bgn_de": "20240101",
            "end_de": "20241231",
        }
    )
    assert [piece.conditions for piece in plan.pieces] == [
        {"corp_code": CORP_CODE, "bgn_de": "20240101", "end_de": "20241231"},
        {"corp_code": "00000002", "bgn_de": "20240101", "end_de": "20241231"},
    ]


def test_the_equity_general_dataset_fetches_only_its_group() -> None:
    pieces = CATALOG["opendart_registration_equity_general"].split(
        corp_codes=[CORP_CODE], bgn_de="20240101", end_de="20241231"
    )
    (piece,) = pieces
    transport = FakeTransport({"estkRs.json": [_json_response(_estk_payload())]})
    rows = piece.fetch(transport, RateLimiter(0.0), TEST_KEY)
    assert [row["title"] for row in rows] == ["일반사항"]
    assert rows[0]["exstk"] == "보통주"
    assert rows[0]["corp_code"] == CORP_CODE


def test_the_pay_plan_defaults_to_the_annual_report() -> None:
    pieces = CATALOG["opendart_officer_pay_v2"].split(
        corp_codes=[CORP_CODE], bsns_years=["2026", "2025"]
    )
    assert [piece.conditions for piece in pieces] == [
        {"corp_code": CORP_CODE, "bsns_year": "2026", "reprt_code": "11011"},
        {"corp_code": CORP_CODE, "bsns_year": "2025", "reprt_code": "11011"},
    ]


def test_the_pay_dataset_returns_the_person_rows() -> None:
    pieces = CATALOG["opendart_officer_pay_v2"].split(corp_codes=[CORP_CODE], bsns_years=["2026"])
    (piece,) = pieces
    transport = FakeTransport({"hmvAuditIndvdlBySttusV2.json": [_json_response(_pay_payload())]})
    rows = piece.fetch(transport, RateLimiter(0.0), TEST_KEY)
    assert [row["nm"] for row in rows] == ["나다라", "나다라", "사아자"]
    assert {row["bsns_year"] for row in rows} == {"2026"}
    assert {row["reprt_code"] for row in rows} == {"11011"}


def test_the_registration_plan_refuses_a_backwards_period() -> None:
    with pytest.raises(ValueError):
        CATALOG["opendart_registration_equity_general"].plan(
            {"corp_codes": [CORP_CODE], "bgn_de": "20241231", "end_de": "20240101"}
        )


def test_the_registration_plan_refuses_a_day_that_is_not_in_the_calendar() -> None:
    with pytest.raises(ValueError):
        CATALOG["opendart_registration_equity_general"].plan(
            {"corp_codes": [CORP_CODE], "bgn_de": "20240231", "end_de": "20241231"}
        )


def test_the_registration_plan_requires_the_period() -> None:
    with pytest.raises(ValueError, match="end_de 조건이 필요합니다"):
        CATALOG["opendart_registration_equity_general"].plan(
            {"corp_codes": [CORP_CODE], "bgn_de": "20240101"}
        )
