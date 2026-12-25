"""행정규칙 본문 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    MissingApiKeyError,
    RateLimiter,
)
from automaticrest.collect.presets.admrul_text import (
    EXTRA_PART_FIELDS,
    ID_PARAM,
    NO_BODY,
    OUTPUT_TYPE,
    RULE_FIELDS,
    SOURCE,
    TARGET,
    AdmrulTextClient,
    collect_admrul_texts,
)
from automaticrest.collect.presets.law_go_kr import BASE_URL, KEY_ENV_VAR

TEST_OC = "admrul-oc-1122334455"
SECRET_OC = "oc 비밀/값+기호"
QUOTED_OC = urllib.parse.quote(SECRET_OC, safe="")
PLUS_OC = urllib.parse.quote_plus(SECRET_OC)

RULE_ID = 2100000012345
MASK = "****"
OUTER_KEY = "AdmrulInfo"
WRAPPER_KEY = "행정규칙"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


def _rule(**overrides: object) -> dict[str, Any]:
    """가이드가 이름 지은 행정규칙 필드를 모두 담은 응답 객체를 만든다."""
    rule: dict[str, Any] = {
        "행정규칙일련번호": RULE_ID,
        "행정규칙명": "가나다 업무 운영규정",
        "행정규칙종류": "규정",
        "행정규칙종류코드": "01",
        "발령일자": 20260102,
        "발령번호": "제2026-1호",
        "제개정구분명": "제정",
        "제개정구분코드": "1",
        "조문형식여부": "Y",
        "행정규칙ID": 210000001,
        "소관부처명": "가나다부",
        "소관부처코드": "1234567",
        "상위부처명": "가나다부",
        "담당부서기관코드": "1234567000",
        "담당부서기관명": "가나다부 운영과",
        "담당자명": "홍가나",
        "전화번호": "02-1234-5678",
        "현행여부": "Y",
        "시행일자": "20260102",
        "생성일자": "20260103",
    }
    rule.update(overrides)
    return rule


def _payload(
    rule: dict[str, Any],
    *,
    root: str = OUTER_KEY,
    wrapper: str = WRAPPER_KEY,
) -> dict[str, Any]:
    """행정규칙 객체를 임의의 겉이름 아래에 넣은 응답을 만든다."""
    return {root: {wrapper: rule}}


def _expected_row(
    rule: dict[str, Any],
    sequence: object,
    label: str,
    slots: dict[str, object],
) -> dict[str, Any]:
    """한 부분 행의 기대값을 만든다. 빠졌거나 널인 필드는 빈칸이다."""
    row: dict[str, Any] = {}
    for name in RULE_FIELDS:
        value = rule.get(name)
        row[name] = "" if value is None else value
    row["순서"] = sequence
    row["구분"] = label
    for name in ("번호", "가지번호", "제목", "내용", "파일링크", *EXTRA_PART_FIELDS):
        row[name] = ""
    row.update(slots)
    row["출처"] = SOURCE
    return row


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


class RaisingTransport:
    """준비한 예외를 그대로 내고 받은 주소를 기록한다."""

    def __init__(self, factory: Callable[[str], Exception]) -> None:
        self._factory = factory
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        raise self._factory(url)


def _client(transport: FakeTransport, oc: str = TEST_OC) -> AdmrulTextClient:
    return AdmrulTextClient(oc, transport=transport, limiter=RateLimiter(0.0))


def test_constants_match_the_official_guide() -> None:
    assert BASE_URL == "https://www.law.go.kr/DRF"
    assert TARGET == "admrul"
    assert OUTPUT_TYPE == "JSON"
    assert ID_PARAM == "ID"
    assert KEY_ENV_VAR == "AUTOMATICREST_LAW_OC"
    assert SOURCE == "법제처 국가법령정보센터"
    assert NO_BODY == "본문 없음"


def test_request_url_has_the_documented_shape() -> None:
    transport = FakeTransport([_json(_payload(_rule()))])
    _client(transport).text(RULE_ID)
    url = transport.urls[0]
    assert url.startswith("https://www.law.go.kr/DRF/lawService.do?")
    query = _query(url)
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["admrul"]
    assert query[ID_PARAM] == [str(RULE_ID)]
    assert query["type"] == ["JSON"]


def test_the_id_accepts_a_digits_string_with_spaces() -> None:
    transport = FakeTransport([_json(_payload(_rule()))])
    _client(transport).text(f"  {RULE_ID} ")
    assert _query(transport.urls[0])[ID_PARAM] == [str(RULE_ID)]


def test_oc_comes_from_the_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "env-oc-98765")
    transport = FakeTransport([_json(_payload(_rule()))])
    client = AdmrulTextClient(transport=transport, limiter=RateLimiter(0.0))
    client.text(RULE_ID)
    assert _query(transport.urls[0])["OC"] == ["env-oc-98765"]


def test_missing_oc_raises_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    transport = FakeTransport([])
    limiter = RateLimiter(0.0)
    with pytest.raises(MissingApiKeyError):
        AdmrulTextClient(transport=transport, limiter=limiter)


def test_repr_hides_the_oc() -> None:
    text = repr(_client(FakeTransport([])))
    assert text == f"AdmrulTextClient(oc={MASK})"


def test_access_denied_envelope_becomes_access_denied_error() -> None:
    body = _json(
        {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": "OPEN API 호출 시 서버장비의 IP주소 및 도메인주소를 등록해 주세요.",
        }
    )
    client = _client(FakeTransport([body]))
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "access-denied"
    assert caught.value.status == 200
    assert "IP주소 및 도메인주소를 등록해 주세요." in caught.value.message


def test_http_error_uses_the_status_code() -> None:
    transport = FakeTransport([(500, b"<html>server error</html>")])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "500"
    assert caught.value.status == 500


def test_non_json_body_is_invalid_response() -> None:
    transport = FakeTransport([(200, b"<html>not-json</html>")])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_json_array_body_is_invalid_response() -> None:
    transport = FakeTransport([(200, b'[{"a": 1}]')])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_json_without_the_named_fields_is_invalid_response() -> None:
    transport = FakeTransport([_json({"기타": {"값": 1}})])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_rule_object_is_found_under_any_outer_key() -> None:
    rule = _rule(조문내용=["제1조(목적) 이 규칙은 보기를 정한다."])
    transport = FakeTransport([_json(_payload(rule, root="완전다른루트", wrapper="다른이름"))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["행정규칙명"] == "가나다 업무 운영규정"
    assert rows[0]["내용"] == "제1조(목적) 이 규칙은 보기를 정한다."


def test_parts_are_found_wherever_they_stand() -> None:
    rule: dict[str, Any] = {
        "행정규칙일련번호": RULE_ID,
        "행정규칙명": "가나다 업무 운영규정",
        "본문": {"조문내용": ["제1조(목적) 이 규칙은 보기를 정한다."]},
        "첨부": {
            "첨부파일": [{"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/file"}]
        },
    }
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["조문", "첨부파일"]
    assert rows[0]["내용"] == "제1조(목적) 이 규칙은 보기를 정한다."
    assert rows[1]["제목"] == "가나다 안내문"


def test_one_row_per_article_item() -> None:
    rule = _rule(조문내용=["제1장 총칙", "제1조(목적) 이 규칙은 보기를 정한다."])
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["순서"] for row in rows] == [1, 2]
    assert [row["구분"] for row in rows] == ["조문", "조문"]
    assert rows[0]["내용"] == "제1장 총칙"
    assert rows[1]["내용"] == "제1조(목적) 이 규칙은 보기를 정한다."
    assert rows[0]["번호"] == ""
    assert rows[0]["출처"] == SOURCE


def test_article_string_gives_one_row() -> None:
    rule = _rule(조문내용="제1조(목적) 이 규칙은 보기를 정한다.")
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["내용"] == "제1조(목적) 이 규칙은 보기를 정한다."


def test_article_item_parts_join_with_a_line_break() -> None:
    rule = _rule(조문내용=[["제1조(목적)", "이 규칙은 보기를 정한다."], "제2조(정의)"])
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert rows[0]["내용"] == "제1조(목적)\n이 규칙은 보기를 정한다."
    assert rows[1]["내용"] == "제2조(정의)"


def test_unknown_article_shape_is_invalid_response() -> None:
    rule = _rule(조문내용={"조문": "제1조"})
    transport = FakeTransport([_json(_payload(rule))])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_unknown_article_item_shape_is_invalid_response() -> None:
    rule = _rule(조문내용=[123])
    transport = FakeTransport([_json(_payload(rule))])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_bokick_object_gives_one_row() -> None:
    rule = _rule(
        조문내용=["제1조(목적) 이 규칙은 보기를 정한다.", "제2조(정의)"],
        부칙={
            "부칙공포일자": "20260102",
            "부칙공포번호": "제2026-1호",
            "부칙내용": [["부칙 <제2026-1호>", "제1조(시행일) 이 규칙은 발령한 날부터 시행한다."]],
        },
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 3
    assert rows[2] == _expected_row(
        rule,
        3,
        "부칙",
        {
            "번호": "제2026-1호",
            "내용": "부칙 <제2026-1호>\n제1조(시행일) 이 규칙은 발령한 날부터 시행한다.",
            "부칙공포일자": "20260102",
        },
    )


def test_bokick_list_gives_one_row_each() -> None:
    rule = _rule(
        부칙=[
            {"부칙공포번호": "제2026-1호", "부칙내용": "부칙 제1"},
            {"부칙공포번호": "제2026-2호", "부칙내용": "부칙 제2"},
        ]
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["부칙", "부칙"]
    assert [row["번호"] for row in rows] == ["제2026-1호", "제2026-2호"]
    assert [row["순서"] for row in rows] == [1, 2]


def test_bokick_text_shapes_join_into_one_row() -> None:
    rule = _rule(
        부칙={
            "부칙공포번호": "제2026-1호",
            "부칙내용": ["부칙 <제2026-1호>", ["제1조", "이 규칙은 시행한다."]],
        }
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["내용"] == "부칙 <제2026-1호>\n제1조\n이 규칙은 시행한다."


def test_unknown_bokick_shape_is_invalid_response() -> None:
    rule = _rule(부칙="부칙 <제2026-1호>")
    transport = FakeTransport([_json(_payload(rule))])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_flat_bokick_fields_give_one_row() -> None:
    rule = _rule(부칙공포번호="제2026-1호", 부칙내용=["부칙 <제2026-1호>", "제1조(시행일)"])
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["구분"] == "부칙"
    assert rows[0]["번호"] == "제2026-1호"
    assert rows[0]["내용"] == "부칙 <제2026-1호>\n제1조(시행일)"
    assert rows[0]["부칙공포일자"] == ""


def test_byeopyo_rows_carry_the_numbered_slots() -> None:
    rule = _rule(
        별표=[
            {
                "별표번호": "1",
                "별표가지번호": "2",
                "별표구분": "서식",
                "별표제목": "가나다 처리기간",
                "별표서식파일링크": "http://example.law/form.hwp",
                "별표서식PDF파일링크": "http://example.law/form.pdf",
                "별표내용": ["별표 1", "처리기간은 7일로 한다."],
            }
        ]
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert rows == [
        _expected_row(
            rule,
            1,
            "별표",
            {
                "번호": "1",
                "가지번호": "2",
                "제목": "가나다 처리기간",
                "내용": "별표 1\n처리기간은 7일로 한다.",
                "파일링크": "http://example.law/form.hwp",
                "별표구분": "서식",
                "별표서식PDF파일링크": "http://example.law/form.pdf",
            },
        )
    ]


def test_byeopyo_object_in_place_of_a_list() -> None:
    rule = _rule(별표={"별표번호": "1", "별표제목": "가나다 처리기간", "별표내용": "별표 1"})
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["구분"] == "별표"
    assert rows[0]["번호"] == "1"
    assert rows[0]["내용"] == "별표 1"


def test_unknown_byeopyo_item_shape_is_invalid_response() -> None:
    rule = _rule(별표=["서식 하나"])
    transport = FakeTransport([_json(_payload(rule))])
    client = _client(transport)
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "invalid-response"


def test_attach_rows_carry_the_name_and_link() -> None:
    rule = _rule(
        첨부파일=[
            {"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/note.hwp"},
            {"첨부파일명": "가나다 서식", "첨부파일링크": "http://example.law/form.hwp"},
        ]
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["첨부파일", "첨부파일"]
    assert [row["제목"] for row in rows] == ["가나다 안내문", "가나다 서식"]
    assert rows[0]["파일링크"] == "http://example.law/note.hwp"
    assert rows[0]["내용"] == ""


def test_attach_object_in_place_of_a_list() -> None:
    rule = _rule(
        첨부파일={"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/note.hwp"}
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["제목"] == "가나다 안내문"


def test_rule_with_only_an_attach_file_is_not_an_error() -> None:
    rule = _rule(
        조문형식여부="N",
        첨부파일=[{"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/note.hwp"}],
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["구분"] == "첨부파일"
    assert rows[0]["제목"] == "가나다 안내문"


def test_rule_without_any_part_gives_a_no_body_row() -> None:
    transport = FakeTransport([_json(_payload(_rule()))])
    rows = _client(transport).text(RULE_ID)
    assert rows == [_expected_row(_rule(), "", NO_BODY, {})]


def test_null_containers_are_no_parts() -> None:
    rule = _rule(조문내용=None, 부칙=None, 별표=None, 첨부파일=None)
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["구분"] for row in rows] == [NO_BODY]


def test_rule_fields_fill_every_row_and_missing_become_empty() -> None:
    rule = _rule(상위부처명=None)
    del rule["소관부처코드"]
    rule["조문내용"] = ["제1조(목적) 이 규칙은 보기를 정한다."]
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert rows[0]["상위부처명"] == ""
    assert rows[0]["소관부처코드"] == ""
    assert rows[0]["행정규칙명"] == "가나다 업무 운영규정"
    assert rows[0]["발령일자"] == 20260102


def test_an_unnamed_rule_field_is_kept() -> None:
    rule = _rule(비고="가나다 사안", 조문내용=["제1조(목적)"])
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert rows[0]["비고"] == "가나다 사안"


def test_person_fields_are_left_out() -> None:
    transport = FakeTransport([_json(_payload(_rule()))])
    rows = _client(transport).text(RULE_ID)
    assert all("담당자명" not in row and "전화번호" not in row for row in rows)


def test_rows_come_in_article_bokick_byeopyo_attach_order() -> None:
    rule = _rule(
        조문내용=["제1조(목적)", "제2조(정의)"],
        부칙={"부칙공포번호": "제2026-1호", "부칙내용": "부칙"},
        별표=[{"별표번호": "1", "별표내용": "별표"}],
        첨부파일=[{"첨부파일명": "가나다 안내문", "첨부파일링크": "http://example.law/note.hwp"}],
    )
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["조문", "조문", "부칙", "별표", "첨부파일"]
    assert [row["순서"] for row in rows] == [1, 2, 3, 4, 5]


def test_a_wrong_id_stops_before_sending() -> None:
    transport = FakeTransport([])
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text(0)
    assert transport.urls == []


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "12a3", ""])
def test_non_numeric_ids_are_rejected(value: Any) -> None:
    transport = FakeTransport([])
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text(value)
    assert transport.urls == []


def test_collect_rejects_an_empty_id_list(tmp_path: Path) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_admrul_texts(
            tmp_path,
            [],
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []


def test_collect_fetches_a_repeated_number_once(tmp_path: Path) -> None:
    rule = _rule(조문내용=["제1조(목적) 이 규칙은 보기를 정한다."])
    transport = FakeTransport([_json(_payload(rule))])
    path = collect_admrul_texts(
        tmp_path,
        [RULE_ID, str(RULE_ID)],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert len(transport.urls) == 1
    with path.open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.reader(stream))) == 2


def test_collect_writes_a_bom_csv_without_the_oc(tmp_path: Path) -> None:
    rule = _rule(조문내용=["제1조(목적) 이 규칙은 보기를 정한다."])
    transport = FakeTransport([_json(_payload(rule))])
    path = collect_admrul_texts(
        tmp_path,
        [RULE_ID],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path.name == "admrul_texts.csv"
    text = path.read_text(encoding="utf-8-sig")
    assert TEST_OC not in text
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")


def test_collect_creates_the_output_directory(tmp_path: Path) -> None:
    transport = FakeTransport([_json(_payload(_rule()))])
    path = collect_admrul_texts(
        tmp_path / "nested",
        [RULE_ID],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path.exists()
    assert path.parent == tmp_path / "nested"


def test_a_key_inside_a_field_is_masked() -> None:
    rule = _rule(행정규칙명=f"가나다 {TEST_OC} 운영규정")
    transport = FakeTransport([_json(_payload(rule))])
    rows = _client(transport).text(RULE_ID)
    assert rows[0]["행정규칙명"] == f"가나다 {MASK} 운영규정"
    assert TEST_OC not in json.dumps(rows, ensure_ascii=False, default=str)


def test_a_key_inside_an_error_is_masked() -> None:
    body = _json(
        {
            "result": "사용자 정보 검증에 실패하였습니다.",
            "msg": f"등록되지 않은 OC입니다: {SECRET_OC} ({QUOTED_OC})",
        }
    )
    client = AdmrulTextClient(SECRET_OC, transport=FakeTransport([body]), limiter=RateLimiter(0.0))
    with pytest.raises(ApiError) as caught:
        client.text(RULE_ID)
    assert caught.value.code == "access-denied"
    assert SECRET_OC not in caught.value.message
    assert QUOTED_OC not in caught.value.message
    assert MASK in caught.value.message


def test_connection_error_masks_both_encoded_oc_forms() -> None:
    transport = RaisingTransport(lambda url: ApiConnectionError(f"연결하지 못했습니다: {url}"))
    client = AdmrulTextClient(SECRET_OC, transport=transport, limiter=RateLimiter(0.0))
    with pytest.raises(ApiConnectionError) as caught:
        client.text(RULE_ID)
    text = str(caught.value)
    assert SECRET_OC not in text
    assert QUOTED_OC not in text
    assert PLUS_OC not in text
    assert MASK in text


def test_parts_beside_the_rule_object_are_not_lost() -> None:
    payload = {
        "AdmRulService": {
            "행정규칙기본정보": _rule(),
            "조문내용": ["제1조"],
            "부칙": {"부칙공포번호": "1", "부칙내용": "부칙"},
            "별표": {
                "별표단위": [
                    {"별표번호": "1", "별표키": "가", "별표내용": "a"},
                    {"별표번호": "2", "별표내용": "b"},
                ]
            },
            "첨부파일": {"첨부파일명": "안내", "첨부파일링크": "주소"},
        }
    }
    rows = _client(FakeTransport([_json(payload)])).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["조문", "부칙", "별표", "별표", "첨부파일"]
    assert [row["번호"] for row in rows[2:4]] == ["1", "2"]
    assert rows[2]["별표키"] == "가"


def test_side_by_side_lists_give_one_row_each() -> None:
    payload = {
        "AdmRulService": {
            "행정규칙기본정보": _rule(),
            "조문내용": "",
            "부칙": {
                "부칙공포일자": ["20260102", "20260304"],
                "부칙내용": ["부칙 <제2026-1호> 발령한 날부터", ["부칙 <제2026-2호>", "제1조"]],
                "부칙공포번호": ["2026-1", "2026-2"],
            },
            "첨부파일": {
                "첨부파일링크": ["http://example.law/1", "http://example.law/2"],
                "첨부파일명": ["가나다 안내문.hwp", "가나다 안내문.pdf"],
            },
        }
    }
    rows = _client(FakeTransport([_json(payload)])).text(RULE_ID)
    assert [row["구분"] for row in rows] == ["부칙", "부칙", "첨부파일", "첨부파일"]
    assert [(row["번호"], row["부칙공포일자"], row["내용"]) for row in rows[:2]] == [
        ("2026-1", "20260102", "부칙 <제2026-1호> 발령한 날부터"),
        ("2026-2", "20260304", "부칙 <제2026-2호>\n제1조"),
    ]
    assert [(row["제목"], row["파일링크"]) for row in rows[2:]] == [
        ("가나다 안내문.hwp", "http://example.law/1"),
        ("가나다 안내문.pdf", "http://example.law/2"),
    ]


def test_lists_of_other_lengths_are_not_paired() -> None:
    rule = _rule(부칙={"부칙공포번호": ["1", "2"], "부칙내용": ["부칙 하나"]})
    rows = _client(FakeTransport([_json(_payload(rule))])).text(RULE_ID)
    assert len(rows) == 1
    assert rows[0]["번호"] == ["1", "2"]
    assert rows[0]["내용"] == "부칙 하나"


def test_empty_parts_are_no_parts() -> None:
    rule = _rule(조문내용="", 부칙="", 별표="", 첨부파일="")
    rows = _client(FakeTransport([_json(_payload(rule))])).text(RULE_ID)
    assert [row["구분"] for row in rows] == [NO_BODY]
