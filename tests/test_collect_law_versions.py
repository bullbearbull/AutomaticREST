"""법령 판 목록·판 전문 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect import client as collect_client
from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    RateLimiter,
    TooManyPagesError,
)
from automaticrest.collect.presets.law_versions import (
    EXTRA_TEXT_COLUMNS,
    LIST_FIELDS,
    SOURCE,
    TEXT_COLUMNS,
    LawVersionClient,
    collect_law_versions,
)

TEST_OC = "law-oc-1234567890"
MASK = "****"
LAW_ID = "010513"
NOW = datetime(2026, 12, 26, 2, 16, 42, tzinfo=timezone.utc)
STAMP = "2026-12-26T02:16:42Z"
FULL_WIDTH_TWO = "\uff12"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 받은 주소를 기록한다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]] = ()) -> None:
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


def _clock() -> datetime:
    return NOW


def _client(
    transport: FakeTransport | RaisingTransport, clock: Callable[[], datetime] | None = _clock
) -> LawVersionClient:
    return LawVersionClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=clock)


def _version_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "법령일련번호": "166520",
        "현행연혁코드": "연혁",
        "법령명한글": "가나다법",
        "법령약칭명": "가나다법 약칭",
        "법령ID": LAW_ID,
        "공포일자": "20150105",
        "공포번호": "12345",
        "제개정구분명": "일부개정",
        "소관부처코드": "1234567",
        "소관부처명": "가나다부",
        "법령구분명": "법률",
        "공동부령구분": "",
        "시행일자": "20151007",
        "자법타법여부": "",
        "법령상세링크": "/DRF/lawService.do?target=eflaw&MST=166520&efYd=20151007&type=JSON",
    }
    row.update(changes)
    return row


def _list_payload(
    rows: object,
    *,
    total: object = 1,
    page: object = 1,
    root: str = "LawSearch",
    row_key: str = "law",
) -> dict[str, Any]:
    section: dict[str, Any] = {"target": "eflaw", "totalCnt": total, "page": page}
    if rows is not None:
        section[row_key] = rows
    return {root: section}


def _article_unit() -> dict[str, Any]:
    return {
        "조문번호": "2",
        "조문가지번호": "0",
        "조문여부": "조문",
        "조문제목": "정의",
        "조문시행일자": "20151007",
        "조문제개정유형": "일부개정",
        "조문이동이전": "5",
        "조문이동이후": "2",
        "조문변경여부": "Y",
        "조문내용": "제2조(정의)",
        "조문참고자료": "[전문개정 2015.1.5]",
        "항": [
            {
                "항번호": "①",
                "항제개정유형": "전부개정",
                "항제개정일자문자열": "2015.10.7",
                "항내용": "① 뜻은 다음과 같다.",
                "호": [
                    {
                        "호번호": "1.",
                        "호내용": "1. 보기",
                        "목": [{"목번호": "가.", "목내용": "가. 둘째"}],
                    }
                ],
            }
        ],
    }


def _sample_text(
    *,
    mst: str = "166520",
    ef_yd: str = "20151007",
    pub: str = "20150105",
) -> dict[str, Any]:
    return {
        "법령": {
            "법령키": f"0010513{pub}12345",
            "법령일련번호": mst,
            "기본정보": {
                "법령ID": LAW_ID,
                "법령명_한글": "가나다법",
                "공포일자": pub,
                "공포번호": "12345",
                "시행일자": ef_yd,
                "법종구분": {"content": "법률", "법종구분코드": "A0002"},
                "소관부처": {"content": "가나다부", "소관부처코드": "1234567"},
            },
            "조문": {
                "조문단위": [
                    {
                        "조문번호": "1",
                        "조문여부": "전문",
                        "조문시행일자": ef_yd,
                        "조문내용": "제1장 총칙",
                    },
                    _article_unit(),
                ]
            },
            "부칙": {
                "부칙단위": [
                    {
                        "부칙공포일자": pub,
                        "부칙공포번호": "12345",
                        "부칙내용": [["부칙 <제12345호>", "이 법은 공포한 날부터 시행한다."]],
                    }
                ]
            },
            "제개정이유내용": [["이유 첫째", "이유 둘째"]],
            "개정문내용": "개정문 본문",
        }
    }


def _text_response(row: dict[str, Any]) -> tuple[int, bytes]:
    return _json(
        _sample_text(
            mst=str(row["법령일련번호"]),
            ef_yd=str(row["시행일자"]),
            pub=str(row["공포일자"]),
        )
    )


def test_versions_request_has_the_documented_shape() -> None:
    transport = FakeTransport([_json(_list_payload([_version_row()]))])
    _client(transport).versions(LAW_ID)
    url = transport.urls[0]
    assert url.startswith("https://www.law.go.kr/DRF/lawSearch.do?")
    query = _query(url)
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["eflaw"]
    assert query["LID"] == [LAW_ID]
    assert query["nw"] == ["1,2,3"]
    assert query["sort"] == ["efasc"]
    assert query["display"] == ["100"]
    assert query["page"] == ["1"]
    assert query["type"] == ["JSON"]


def test_text_request_uses_mst_and_ef_yd_in_place_of_id() -> None:
    transport = FakeTransport([_json(_sample_text())])
    _client(transport).text("166520", "20151007")
    url = transport.urls[0]
    assert url.startswith("https://www.law.go.kr/DRF/lawService.do?")
    query = _query(url)
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["eflaw"]
    assert query["MST"] == ["166520"]
    assert query["efYd"] == ["20151007"]
    assert query["type"] == ["JSON"]
    assert "ID" not in query


def test_versions_keeps_split_dates_drops_exact_repeats_and_sorts() -> None:
    first = _version_row(법령일련번호="166520", 시행일자="20151007", 공포일자="20150105")
    split_late = _version_row(
        법령일련번호="283735", 시행일자="20270228", 공포일자="20260227", 공포번호="21392"
    )
    split_early = _version_row(
        법령일련번호="283735", 시행일자="20260828", 공포일자="20260227", 공포번호="21392"
    )
    payload = _list_payload([split_late, first, dict(first), split_early], total=3)
    rows = _client(FakeTransport([_json(payload)])).versions(LAW_ID)
    assert [(row["법령일련번호"], row["시행일자"]) for row in rows] == [
        ("166520", "20151007"),
        ("283735", "20260828"),
        ("283735", "20270228"),
    ]


def test_versions_drops_an_exact_repeat_even_from_another_page() -> None:
    seen = _version_row(법령일련번호="1")
    transport = FakeTransport(
        [
            _json(_list_payload([seen], total=150, page=1)),
            _json(_list_payload([_version_row(법령일련번호="1")], total=150, page=2)),
        ]
    )
    client = _client(transport, clock=lambda: NOW)
    rows = client.versions(LAW_ID)
    assert len(rows) == 1
    assert len(transport.urls) == 2


def test_versions_ties_are_ordered_by_promulgation_date_then_number() -> None:
    ten = _version_row(법령일련번호="1", 시행일자="20260101", 공포일자="20250101", 공포번호="10")
    nine = _version_row(법령일련번호="2", 시행일자="20260101", 공포일자="20250101", 공포번호="9")
    old = _version_row(법령일련번호="3", 시행일자="20260101", 공포일자="20240101", 공포번호="99")
    payload = _list_payload([ten, nine, old], total=3)
    rows = _client(FakeTransport([_json(payload)])).versions(LAW_ID)
    assert [row["법령일련번호"] for row in rows] == ["3", "2", "1"]


def test_versions_row_has_the_documented_columns_source_and_received_time() -> None:
    row = {
        **_version_row(),
        "법령일련번호": 166520,
        "시행일자": 20151007,
        "공포일자": 20150105,
        "공포번호": 12345,
    }
    rows = _client(FakeTransport([_json(_list_payload([row]))])).versions(LAW_ID)
    assert list(rows[0]) == [*LIST_FIELDS, "출처", "받은때"]
    assert rows[0]["법령일련번호"] == "166520"
    assert rows[0]["시행일자"] == "20151007"
    assert rows[0]["공포번호"] == "12345"
    assert rows[0]["출처"] == SOURCE
    assert rows[0]["받은때"] == STAMP


def test_versions_missing_fields_are_empty_and_unknown_fields_keep_their_column() -> None:
    row = _version_row(법령약칭명=None, 공동부령구분=None, 알수없는칸="값")
    del row["자법타법여부"]
    rows = _client(FakeTransport([_json(_list_payload([row]))])).versions(LAW_ID)
    assert rows[0]["법령약칭명"] == ""
    assert rows[0]["공동부령구분"] == ""
    assert rows[0]["자법타법여부"] == ""
    assert rows[0]["알수없는칸"] == "값"
    assert list(rows[0])[-3:] == ["알수없는칸", "출처", "받은때"]


def test_versions_accepts_law_id_without_leading_zeros_in_the_answer() -> None:
    row = _version_row(법령ID=10513)
    rows = _client(FakeTransport([_json(_list_payload([row]))])).versions(LAW_ID)
    assert rows[0]["법령ID"] == "10513"


def test_versions_rejects_a_row_of_another_law() -> None:
    row = _version_row(법령ID="010514")
    client = _client(FakeTransport([_json(_list_payload([row]))]))
    with pytest.raises(ApiError) as info:
        client.versions(LAW_ID)
    assert info.value.code == "invalid-response"
    assert LAW_ID not in info.value.message
    assert "010514" not in info.value.message


def test_versions_rejects_a_row_without_a_serial_number_or_date() -> None:
    row = _version_row(법령일련번호="")
    client = _client(FakeTransport([_json(_list_payload([row]))]))
    with pytest.raises(ApiError) as info:
        client.versions(LAW_ID)
    assert info.value.code == "invalid-response"
    wrong = _version_row(시행일자="20250230")
    client = _client(FakeTransport([_json(_list_payload([wrong]))]))
    with pytest.raises(ApiError) as info:
        client.versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_versions_accepts_one_object_in_place_of_a_list_under_other_names() -> None:
    one = _client(FakeTransport([_json(_list_payload(_version_row(), root="EfYdSearch"))]))
    assert len(one.versions(LAW_ID)) == 1
    flat = {
        "totalCnt": "1",
        "page": "1",
        "rows": [_version_row()],
    }
    assert len(_client(FakeTransport([_json(flat)])).versions(LAW_ID)) == 1
    under_other_key = _list_payload([_version_row()], root="완전히다른이름", row_key="버전들")
    assert len(_client(FakeTransport([_json(under_other_key)])).versions(LAW_ID)) == 1


def test_versions_finds_named_fields_in_an_unexpected_place() -> None:
    nested = _version_row(법령명한글={"content": "가나다법"})
    moved = {
        "법령일련번호": nested.pop("법령일련번호"),
        "더안쪽": {"현행연혁코드": nested.pop("현행연혁코드"), **nested},
    }
    rows = _client(FakeTransport([_json(_list_payload([moved]))])).versions(LAW_ID)
    assert rows[0]["법령일련번호"] == "166520"
    assert rows[0]["현행연혁코드"] == "연혁"
    assert rows[0]["법령명한글"] == "가나다법"
    assert rows[0]["법령ID"] == LAW_ID
    assert rows[0]["시행일자"] == "20151007"


def test_versions_walks_every_page() -> None:
    def rows(count: int, start: int) -> list[dict[str, Any]]:
        return [_version_row(법령일련번호=str(number)) for number in range(start, start + count)]

    transport = FakeTransport(
        [
            _json(_list_payload(rows(100, 1), total="150", page=1)),
            _json(_list_payload(rows(50, 101), total="150", page=2)),
        ]
    )
    result = _client(transport).versions(LAW_ID)
    assert len(result) == 150
    assert [_query(url)["page"][0] for url in transport.urls] == ["1", "2"]


def test_versions_without_total_count_stops_after_the_first_page() -> None:
    payload: dict[str, Any] = {"LawSearch": {"page": "1", "law": [_version_row()]}}
    transport = FakeTransport([_json(payload)])
    assert len(_client(transport).versions(LAW_ID)) == 1
    assert len(transport.urls) == 1


def test_versions_with_no_rows_and_zero_total_is_empty() -> None:
    payload = _list_payload(None, total=0)
    assert _client(FakeTransport([_json(payload)])).versions(LAW_ID) == []


def test_versions_page_echo_mismatch_is_invalid_response() -> None:
    transport = FakeTransport(
        [
            _json(_list_payload([_version_row(법령일련번호="1")], total=150, page=1)),
            _json(_list_payload([_version_row(법령일련번호="2")], total=150, page=1)),
        ]
    )
    with pytest.raises(ApiError) as info:
        _client(transport).versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_versions_raises_when_pages_exceed_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(collect_client, "MAX_PAGES", 1)
    transport = FakeTransport([_json(_list_payload([_version_row()], total=150))])
    with pytest.raises(TooManyPagesError):
        _client(transport).versions(LAW_ID)


@pytest.mark.parametrize(
    ("response", "code"),
    [
        ((200, b"<html>error</html>"), "invalid-response"),
        ((200, b"not-json"), "invalid-response"),
        (_json({"결과": {"값": 1}}), "invalid-response"),
        (_json({"result": "검증 실패", "msg": "등록되지 않은 OC입니다."}), "access-denied"),
        ((500, b"<html>error</html>"), "500"),
    ],
)
def test_versions_bad_answers_are_api_errors(response: tuple[int, bytes], code: str) -> None:
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([response])).versions(LAW_ID)
    assert info.value.code == code


def test_versions_positive_total_without_rows_is_invalid_response() -> None:
    payload = _list_payload(None, total=5)
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_versions_answers_with_named_fields_but_no_rows_is_invalid_response() -> None:
    payload = _list_payload([{"다른칸": "값"}], total=1)
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_versions_bad_total_count_is_invalid_response() -> None:
    payload = _list_payload([_version_row()], total=FULL_WIDTH_TWO)
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_versions_rejects_a_conflicting_duplicate() -> None:
    same_key = [_version_row(), _version_row(법령명한글="다른이름")]
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(_list_payload(same_key, total=2))])).versions(LAW_ID)
    assert info.value.code == "invalid-response"


def test_text_rows_carry_law_text_columns_and_the_version_columns() -> None:
    rows = _client(FakeTransport([_json(_sample_text())])).text("166520", "20151007")
    assert list(rows[0]) == list(TEXT_COLUMNS)
    assert [row["순서"] for row in rows] == list(range(1, 9))
    assert [row["구분"] for row in rows] == [
        "제목",
        "조",
        "항",
        "호",
        "목",
        "부칙",
        "제개정이유",
        "개정문",
    ]
    assert all(row["출처"] == SOURCE for row in rows)
    assert all(row["받은때"] == STAMP for row in rows)
    assert all(row["법령일련번호"] == "166520" for row in rows)
    article = rows[1]
    assert (article["조문번호"], article["조문가지번호"]) == ("2", "0")
    assert article["조문제목"] == "정의"
    assert article["내용"] == "제2조(정의)"
    assert article["조문참고자료"] == "[전문개정 2015.1.5]"
    assert (
        article["조문제개정유형"],
        article["조문이동이전"],
        article["조문이동이후"],
        article["조문변경여부"],
    ) == ("일부개정", "5", "2", "Y")
    assert (article["항제개정유형"], article["항제개정일자문자열"]) == ("", "")


def test_text_paragraph_rows_carry_their_own_and_inherited_amendment_fields() -> None:
    rows = _client(FakeTransport([_json(_sample_text())])).text("166520", "20151007")
    hang, ho, mok = rows[2], rows[3], rows[4]
    assert (hang["항번호"], hang["내용"]) == ("①", "① 뜻은 다음과 같다.")
    assert (hang["항제개정유형"], hang["항제개정일자문자열"]) == ("전부개정", "2015.10.7")
    assert hang["조문이동이전"] == "5"
    assert (ho["호번호"], ho["내용"]) == ("1.", "1. 보기")
    assert (ho["항제개정유형"], ho["조문이동이후"]) == ("전부개정", "2")
    assert (mok["목번호"], mok["내용"]) == ("가.", "가. 둘째")
    assert mok["항제개정유형"] == "전부개정"


def test_text_reason_and_amendment_become_rows() -> None:
    rows = _client(FakeTransport([_json(_sample_text())])).text("166520", "20151007")
    reason, amendment = rows[6], rows[7]
    assert reason["구분"] == "제개정이유"
    assert reason["내용"] == "이유 첫째\n이유 둘째"
    assert amendment["구분"] == "개정문"
    assert amendment["내용"] == "개정문 본문"
    assert all(reason[name] == "" for name in EXTRA_TEXT_COLUMNS)
    assert reason["조문번호"] == ""


def test_text_preamble_row_keeps_its_promulgation_numbers() -> None:
    rows = _client(FakeTransport([_json(_sample_text())])).text("166520", "20151007")
    preamble = rows[5]
    assert preamble["구분"] == "부칙"
    assert preamble["내용"] == "부칙 <제12345호>\n이 법은 공포한 날부터 시행한다."
    assert (preamble["부칙공포일자"], preamble["부칙공포번호"]) == ("20150105", "12345")
    assert preamble["조문번호"] == ""
    assert preamble["조문제개정유형"] == ""


def test_text_drops_reason_rows_when_the_fields_are_absent() -> None:
    payload = _sample_text()
    del payload["법령"]["제개정이유내용"]
    del payload["법령"]["개정문내용"]
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert [row["구분"] for row in rows] == ["제목", "조", "항", "호", "목", "부칙"]


def test_text_finds_reason_and_amendment_inside_wrapper_objects() -> None:
    payload = _sample_text()
    reason = payload["법령"].pop("제개정이유내용")
    amendment = payload["법령"].pop("개정문내용")
    payload["법령"]["제개정이유"] = {"제개정이유내용": reason}
    payload["법령"]["개정문"] = {"개정문내용": {"content": amendment}}
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert [row["구분"] for row in rows][-2:] == ["제개정이유", "개정문"]
    assert rows[-2]["내용"] == "이유 첫째\n이유 둘째"
    assert rows[-1]["내용"] == "개정문 본문"


def test_text_finds_amendment_fields_nested_in_an_article() -> None:
    payload = _sample_text()
    article = payload["법령"]["조문"]["조문단위"][1]
    moved = {
        "조문제개정유형": article.pop("조문제개정유형"),
        "조문이동이전": article.pop("조문이동이전"),
        "조문이동이후": article.pop("조문이동이후"),
        "조문변경여부": article.pop("조문변경여부"),
    }
    article["변경정보"] = moved
    article["항"][0]["개정정보"] = {
        "항제개정유형": article["항"][0].pop("항제개정유형"),
        "항제개정일자문자열": article["항"][0].pop("항제개정일자문자열"),
    }
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert rows[1]["조문제개정유형"] == "일부개정"
    assert (rows[1]["조문이동이전"], rows[1]["조문이동이후"]) == ("5", "2")
    assert rows[1]["조문변경여부"] == "Y"
    assert rows[2]["항제개정유형"] == "전부개정"
    assert rows[2]["항제개정일자문자열"] == "2015.10.7"
    assert "변경정보" not in rows[1]
    assert "개정정보" not in rows[2]


def test_text_stops_when_an_article_field_sits_in_a_paragraph() -> None:
    payload = _sample_text()
    payload["법령"]["조문"]["조문단위"][1]["항"][0]["조문이동이전"] = "9"
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert info.value.code == "invalid-response"


def test_text_stops_when_a_paragraph_field_sits_on_a_clause() -> None:
    payload = _sample_text()
    payload["법령"]["조문"]["조문단위"][1]["항"][0]["호"][0]["항제개정유형"] = "일부개정"
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert info.value.code == "invalid-response"


def test_text_stops_when_a_reason_field_appears_in_two_places() -> None:
    payload = _sample_text()
    payload["법령"]["기본정보"]["제개정이유내용"] = "다른 이유"
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert info.value.code == "invalid-response"


def test_text_accepts_single_objects_in_place_of_lists() -> None:
    payload = _sample_text()
    root = payload["법령"]
    root["조문"]["조문단위"] = root["조문"]["조문단위"][1]
    root["조문"]["조문단위"]["항"] = root["조문"]["조문단위"]["항"][0]
    root["조문"]["조문단위"]["항"]["호"] = root["조문"]["조문단위"]["항"]["호"][0]
    root["부칙"]["부칙단위"] = root["부칙"]["부칙단위"][0]
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert [row["구분"] for row in rows] == ["조", "항", "호", "목", "부칙", "제개정이유", "개정문"]


def test_text_accepts_article_units_given_directly_as_a_list() -> None:
    payload = _sample_text()
    root = payload["법령"]
    root["조문"] = root["조문"]["조문단위"]
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert [row["구분"] for row in rows][:2] == ["제목", "조"]


def test_text_accepts_a_law_given_as_a_one_item_list() -> None:
    payload = _sample_text()
    payload = {"법령": [payload["법령"]]}
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert rows[0]["내용"] == "제1장 총칙"


def test_text_takes_the_serial_from_the_basic_info_when_the_root_has_none() -> None:
    payload = _sample_text()
    root = payload["법령"]
    del root["법령일련번호"]
    root["기본정보"]["법령일련번호"] = "166520"
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert rows[0]["법령일련번호"] == "166520"


def test_text_keeps_an_unknown_field_as_its_own_column() -> None:
    payload = _sample_text()
    payload["법령"]["기본정보"]["새이름"] = "새값"
    payload["법령"]["조문"]["조문단위"][1]["덧붙임"] = 12
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert rows[0]["새이름"] == "새값"
    assert "덧붙임" not in rows[0]
    assert rows[1]["덧붙임"] == "12"
    assert rows[2]["덧붙임"] == "12"
    assert "덧붙임" not in rows[5]


def test_text_rejects_another_effective_date() -> None:
    payload = _sample_text(ef_yd="20151008")
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert info.value.code == "invalid-response"


def test_text_rejects_another_promulgation_date_when_one_is_expected() -> None:
    payload = _sample_text(pub="20150106")
    client = _client(FakeTransport([_json(payload)]))
    assert client.text("166520", "20151007")[0]["구분"] == "제목"
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007", pub_date="20150105")
    assert info.value.code == "invalid-response"


def test_text_rejects_another_serial_number() -> None:
    payload = _sample_text(mst="166521")
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert info.value.code == "invalid-response"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        ((200, b"<html>error</html>"), "invalid-response"),
        ((200, b"not-json"), "invalid-response"),
        (_json({"result": "검증 실패", "msg": "등록되지 않은 OC입니다."}), "access-denied"),
        (_json({"결과": {"값": 1}}), "invalid-response"),
        (_json({"법령": {"기본정보": {"법령ID": LAW_ID}}}), "invalid-response"),
        ((503, b"down"), "503"),
    ],
)
def test_text_bad_answers_are_api_errors(response: tuple[int, bytes], code: str) -> None:
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([response])).text("166520", "20151007")
    assert info.value.code == code


def test_text_without_basic_info_looks_for_it_deeper() -> None:
    payload = _sample_text()
    root = payload["법령"]
    info = root.pop("기본정보")
    root["법령정보"] = {"기본정보": info}
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert rows[0]["법령명"] == "가나다법"
    assert rows[0]["소관부처"] == "가나다부"


def test_the_oc_is_masked_in_list_rows_links_and_errors() -> None:
    link = f"https://www.law.go.kr/DRF/lawService.do?OC={TEST_OC}&target=eflaw&MST=166520"
    row = _version_row(법령상세링크=link)
    rows = _client(FakeTransport([_json(_list_payload([row]))])).versions(LAW_ID)
    assert TEST_OC not in json.dumps(rows, ensure_ascii=False)
    assert MASK in rows[0]["법령상세링크"]
    body = _json({"result": "실패", "msg": f"OC {TEST_OC} 는 막혔습니다."})
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([body])).versions(LAW_ID)
    assert TEST_OC not in info.value.message
    assert MASK in info.value.message
    assert repr(_client(FakeTransport([]))) == f"LawVersionClient(oc={MASK})"


def test_the_oc_is_masked_in_text_rows_and_errors() -> None:
    payload = _sample_text()
    payload["법령"]["조문"]["조문단위"][1]["조문내용"] = f"제2조 {TEST_OC}"
    rows = _client(FakeTransport([_json(payload)])).text("166520", "20151007")
    assert TEST_OC not in json.dumps(rows, ensure_ascii=False)
    assert MASK in rows[1]["내용"]
    body = _json({"result": "실패", "msg": f"OC {TEST_OC} 는 막혔습니다."})
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([body])).text("166520", "20151007")
    assert TEST_OC not in info.value.message
    assert MASK in info.value.message


def test_a_connection_error_masks_the_oc_in_the_url() -> None:
    transport = RaisingTransport(lambda url: ApiConnectionError(f"연결하지 못했습니다: {url}"))
    client = _client(transport)
    with pytest.raises(ApiConnectionError) as info:
        client.text("166520", "20151007")
    assert TEST_OC not in str(info.value)
    assert MASK in str(info.value)


@pytest.mark.parametrize("law_id", ["10513", "0105130", "", "   ", "01051a", 10513, None])
def test_versions_rejects_a_bad_law_id_before_sending(law_id: object) -> None:
    transport = FakeTransport()
    client = _client(transport)
    with pytest.raises(ValueError):
        client.versions(law_id)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        collect_law_versions(Path("."), law_id, oc=TEST_OC, transport=transport)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize(
    ("mst", "ef_yd"),
    [
        (0, "20151007"),
        (-1, "20151007"),
        (True, "20151007"),
        ("", "20151007"),
        ("쓰레기", "20151007"),
        ("166520", "2015107"),
        ("166520", "20151007 "),
        ("166520", "20150230"),
        ("166520", "2015-10-07"),
        ("166520", ""),
        ("166520", 20151007),
    ],
)
def test_text_rejects_bad_numbers_and_dates_before_sending(mst: object, ef_yd: object) -> None:
    transport = FakeTransport()
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text(mst, ef_yd)  # type: ignore[arg-type]
    assert transport.urls == []


def test_text_rejects_a_bad_expected_promulgation_date_before_sending() -> None:
    transport = FakeTransport()
    client = _client(transport)
    with pytest.raises(ValueError):
        client.text("166520", "20151007", pub_date="2015010")
    with pytest.raises(ValueError):
        client.text("166520", "20151007", pub_date="20151301")
    assert transport.urls == []


def test_received_time_is_converted_to_utc_from_the_clock_timezone() -> None:
    seoul = datetime(2026, 12, 26, 11, 16, 42, tzinfo=timezone(timedelta(hours=9)))
    transport = FakeTransport([_json(_list_payload([_version_row()]))])
    rows = _client(transport, clock=lambda: seoul).versions(LAW_ID)
    assert rows[0]["받은때"] == STAMP


def test_a_naive_clock_time_is_read_as_utc() -> None:
    naive = datetime(2026, 12, 26, 2, 16, 42)
    transport = FakeTransport([_json(_sample_text())])
    rows = _client(transport, clock=lambda: naive).text("166520", "20151007")
    assert rows[0]["받은때"] == STAMP


def test_collect_writes_the_list_and_one_csv_for_each_version(tmp_path: Path) -> None:
    first = _version_row()
    second = _version_row(
        법령일련번호="283735",
        시행일자="20160101",
        공포일자="20151201",
        공포번호="13579",
        현행연혁코드="현행",
    )
    transport = FakeTransport(
        [
            _json(_list_payload([first, second], total=2)),
            _text_response(first),
            _text_response(second),
        ]
    )
    path = collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    assert path == tmp_path / "law_versions.csv"
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    list_text = path.read_text(encoding="utf-8-sig")
    assert "283735" in list_text and SOURCE in list_text and STAMP in list_text
    directory = tmp_path / "law_versions_text"
    assert sorted(item.name for item in directory.iterdir()) == [
        "166520_20151007.csv",
        "283735_20160101.csv",
    ]
    one = (directory / "166520_20151007.csv").read_text(encoding="utf-8-sig")
    assert "제개정이유" in one and "받은때" in one and STAMP in one
    assert TEST_OC not in one and TEST_OC not in list_text
    assert len(transport.urls) == 3


def test_collect_second_run_fetches_only_versions_not_there_yet(tmp_path: Path) -> None:
    first = _version_row()
    second = _version_row(
        법령일련번호="283735",
        시행일자="20160101",
        공포일자="20151201",
        공포번호="13579",
        현행연혁코드="현행",
    )
    third = _version_row(
        법령일련번호="300001",
        시행일자="20170101",
        공포일자="20161201",
        공포번호="24680",
        현행연혁코드="현행",
    )
    transport = FakeTransport(
        [
            _json(_list_payload([first, second], total=2)),
            _text_response(first),
            _text_response(second),
            _json(_list_payload([first, second, third], total=3)),
            _text_response(third),
        ]
    )
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    directory = tmp_path / "law_versions_text"
    before = (directory / "166520_20151007.csv").read_bytes()
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    assert len(transport.urls) == 5
    assert [item.name for item in directory.iterdir() if item.suffix == ".tmp"] == []
    assert sorted(item.name for item in directory.iterdir()) == [
        "166520_20151007.csv",
        "283735_20160101.csv",
        "300001_20170101.csv",
    ]
    assert (directory / "166520_20151007.csv").read_bytes() == before


def test_collect_fetches_a_version_not_yet_in_force_again_each_time(tmp_path: Path) -> None:
    pending = _version_row(
        법령일련번호="283735",
        시행일자="20270228",
        공포일자="20260227",
        공포번호="21392",
        현행연혁코드="시행예정",
    )
    changed = _sample_text(mst="283735", ef_yd="20270228", pub="20260227")
    changed["법령"]["개정문내용"] = "바뀐 개정문"
    transport = FakeTransport(
        [
            _json(_list_payload([pending], total=1)),
            _text_response(pending),
            _json(_list_payload([pending], total=1)),
            _json(changed),
        ]
    )
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    path = tmp_path / "law_versions_text" / "283735_20270228.csv"
    assert "바뀐 개정문" not in path.read_text(encoding="utf-8-sig")
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    assert len(transport.urls) == 4
    assert "바뀐 개정문" in path.read_text(encoding="utf-8-sig")


def test_collect_fetches_a_future_dated_version_again_even_without_a_status_code(
    tmp_path: Path,
) -> None:
    pending = _version_row(
        법령일련번호="283735",
        시행일자="20270228",
        공포일자="20260227",
        공포번호="21392",
    )
    del pending["현행연혁코드"]
    transport = FakeTransport(
        [
            _json(_list_payload([pending], total=1)),
            _text_response(pending),
            _json(_list_payload([pending], total=1)),
            _text_response(pending),
        ]
    )
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    assert len(transport.urls) == 4


def test_collect_stops_midway_keeping_finished_files_and_no_half_file(tmp_path: Path) -> None:
    first = _version_row()
    second = _version_row(
        법령일련번호="283735",
        시행일자="20160101",
        공포일자="20151201",
        공포번호="13579",
        현행연혁코드="현행",
    )
    transport = FakeTransport(
        [
            _json(_list_payload([first, second], total=2)),
            _text_response(first),
            (200, b"<html>broken</html>"),
        ]
    )
    with pytest.raises(ApiError):
        collect_law_versions(
            tmp_path,
            LAW_ID,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
            clock=_clock,
        )
    assert (tmp_path / "law_versions.csv").is_file()
    directory = tmp_path / "law_versions_text"
    assert [item.name for item in directory.iterdir()] == ["166520_20151007.csv"]
    assert (directory / "166520_20151007.csv").read_bytes().startswith(b"\xef\xbb\xbf")


def test_collect_rejects_a_text_that_is_another_version(tmp_path: Path) -> None:
    listed = _version_row(공포일자="20150105")
    wrong = _sample_text(mst="166520", ef_yd="20151007", pub="20150106")
    transport = FakeTransport([_json(_list_payload([listed], total=1)), _json(wrong)])
    with pytest.raises(ApiError) as info:
        collect_law_versions(
            tmp_path,
            LAW_ID,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
            clock=_clock,
        )
    assert info.value.code == "invalid-response"
    directory = tmp_path / "law_versions_text"
    assert not directory.exists() or list(directory.iterdir()) == []


def test_versions_uses_the_environment_variable_for_the_oc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTOMATICREST_LAW_OC", "env-oc-98765")
    transport = FakeTransport([_json(_list_payload([_version_row()]))])
    client = LawVersionClient(transport=transport, limiter=RateLimiter(0.0), clock=_clock)
    client.versions(LAW_ID)
    assert _query(transport.urls[0])["OC"] == ["env-oc-98765"]


def test_text_with_no_article_and_no_preamble_is_invalid_response() -> None:
    empty = _sample_text()
    del empty["법령"]["조문"], empty["법령"]["부칙"]
    client = _client(FakeTransport([_json(empty)]))
    with pytest.raises(ApiError) as info:
        client.text("166520", "20151007")
    assert info.value.code == "invalid-response"


def test_collect_keeps_the_saved_list_when_the_new_list_is_empty(tmp_path: Path) -> None:
    listed = _version_row()
    transport = FakeTransport(
        [
            _json(_list_payload([listed], total=1)),
            _text_response(listed),
            _json(_list_payload([], total=0)),
        ]
    )
    path = collect_law_versions(
        tmp_path, LAW_ID, oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0), clock=_clock
    )
    before = path.read_bytes()
    with pytest.raises(ApiError):
        collect_law_versions(
            tmp_path,
            LAW_ID,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
            clock=_clock,
        )
    assert path.read_bytes() == before


def test_collect_fetches_once_more_a_file_saved_before_it_took_effect(tmp_path: Path) -> None:
    fields = {
        "법령일련번호": "283735",
        "시행일자": "20270228",
        "공포일자": "20260227",
        "공포번호": "21392",
    }
    pending = _version_row(현행연혁코드="시행예정", **fields)
    current = _version_row(현행연혁코드="현행", **fields)
    changed = _sample_text(mst="283735", ef_yd="20270228", pub="20260227")
    changed["법령"]["개정문내용"] = "바뀐 개정문"
    transport = FakeTransport(
        [
            _json(_list_payload([pending], total=1)),
            _text_response(pending),
            _json(_list_payload([current], total=1)),
            _json(changed),
            _json(_list_payload([current], total=1)),
        ]
    )

    def run(clock: Callable[[], datetime]) -> None:
        collect_law_versions(
            tmp_path,
            LAW_ID,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
            clock=clock,
        )

    later = datetime(2027, 3, 2, tzinfo=timezone.utc)
    run(_clock)
    run(lambda: later)
    run(lambda: later)

    assert len(transport.urls) == 5
    path = tmp_path / "law_versions_text" / "283735_20270228.csv"
    assert "바뀐 개정문" in path.read_text(encoding="utf-8-sig")
