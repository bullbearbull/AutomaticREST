import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_ftc import FIELDS, FtcClient, collect_ftc

KEY = "test-secret"


class FakeTransport:
    def __init__(self, *responses: tuple[int, bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.responses.pop(0)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _decision(**changes: Any) -> dict[str, Any]:
    row = {name: f"{name} 값" for name in FIELDS}
    row["결정문일련번호"] = "00123"
    row["문서유형"] = "의결서"
    row.update(changes)
    return row


def _client(transport: FakeTransport) -> FtcClient:
    return FtcClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def test_decision_has_every_field_and_keeps_unknown_fields() -> None:
    decision = _decision(사건명=f"{KEY} 포함", 알수없음=None)
    transport = FakeTransport((200, _json({"wrapper": [decision]})))
    row = _client(transport).decision("123")

    assert list(row)[: len(FIELDS)] == list(FIELDS)
    assert row["시정권고사항"] == "시정권고사항 값"
    assert row["알수없음"] == ""
    assert row["출처"] == "법제처 국가법령정보센터"
    assert KEY not in json.dumps(row, ensure_ascii=False)
    assert _query(transport.urls[0]) == {
        "OC": [KEY],
        "target": ["ftc"],
        "ID": ["123"],
        "type": ["JSON"],
    }


def test_other_document_kind_fields_are_empty_when_missing() -> None:
    decision = _decision()
    for name in FIELDS:
        if name not in {"결정문일련번호", "문서유형", "사건번호", "사건명"}:
            decision.pop(name)
    row = _client(FakeTransport((200, _json(decision)))).decision(123)
    assert row["회의종류"] == ""
    assert row["시정권고사항"] == ""


def test_details_pair_lists_and_exclude_member_information() -> None:
    decision = _decision(
        피심정보명=["가", "나"],
        피심정보내용=["내용 가", "내용 나"],
        심의정보명="회의",
        심의정보내용="회의 내용",
        각주번호=["1"],
        각주내용=["각주 내용"],
        위원정보="위원 이름",
    )
    rows = _client(FakeTransport((200, _json({"x": decision})))).details(123)

    assert [row["구분"] for row in rows] == ["피심정보", "피심정보", "심의정보", "각주"]
    assert [row["순서"] for row in rows] == [1, 2, 1, 1]
    assert rows[0]["이름"] == "가"
    assert rows[0]["내용"] == "내용 가"
    assert all(
        "위원정보" not in row and "위원 이름" not in json.dumps(row, ensure_ascii=False)
        for row in rows
    )
    assert all(row["출처"] == "법제처 국가법령정보센터" for row in rows)


def test_details_accept_nested_repeated_objects() -> None:
    decision = _decision()
    decision.pop("피심정보명")
    decision.pop("피심정보내용")
    decision["피심정보"] = [
        {"피심정보명": "가", "피심정보내용": "내용 가"},
        {"피심정보명": "나", "피심정보내용": "내용 나"},
    ]
    rows = _client(FakeTransport((200, _json(decision)))).details(123)
    assert [(row["이름"], row["내용"]) for row in rows[:2]] == [
        ("가", "내용 가"),
        ("나", "내용 나"),
    ]


def test_different_list_lengths_are_invalid_response() -> None:
    decision = _decision(피심정보명=["가", "나"], 피심정보내용=["하나"])
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport((200, _json(decision)))).details(123)
    assert exc.value.code == "invalid-response"


def test_decision_and_details_share_one_service_call() -> None:
    transport = FakeTransport((200, _json({"x": _decision()})))
    client = _client(transport)
    client.decision(123)
    client.details("00123")
    assert len(transport.urls) == 1


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html>wrong</html>"),
        (200, b"not json"),
        (200, _json({"result": "error", "msg": f"bad {KEY}"})),
        (200, _json({"wrapper": {"unrelated": "value"}})),
    ],
)
def test_bad_answers_are_api_errors_and_mask_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport(response)).decision(1)
    assert KEY not in str(exc.value)


def test_non_200_status_is_api_error_and_masks_key() -> None:
    response = (500, _json({"result": "error", "msg": f"failed {KEY}"}))
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport(response)).decision(1)
    assert KEY not in str(exc.value)


def test_number_mismatch_is_invalid_response() -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport((200, _json(_decision(결정문일련번호="124"))))).decision(123)
    assert exc.value.code == "invalid-response"


def test_collect_fetches_each_number_once_and_writes_both_files(tmp_path: Path) -> None:
    transport = FakeTransport(
        (200, _json(_decision())),
        (200, _json(_decision(결정문일련번호="456"))),
    )
    decisions, details = collect_ftc(
        tmp_path, ["123", "00123", 456], oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert decisions.name == "ftc_decisions.csv"
    assert details.name == "ftc_details.csv"
    assert decisions.is_file() and details.is_file()
    assert len(transport.urls) == 2


@pytest.mark.parametrize("ids", [[], [""], ["abc"], [True], "123"])
def test_wrong_id_lists_stop_before_request(ids: Any, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_ftc(tmp_path, ids, oc=KEY, transport=transport, limiter=RateLimiter(0.0))
    assert transport.urls == []


def test_details_and_fields_are_found_however_they_nest() -> None:
    payload = {
        "x": {
            "기본": {"결정문일련번호": "123", "사건명": "가상"},
            "본문": {"주문": "주문 글"},
            "피심정보": {"목록": [{"피심정보명": "가", "피심정보내용": "내용 가"}]},
            "각주": {"각주번호": ["1", "2"], "각주내용": ["하나", "둘"]},
        }
    }
    client = _client(FakeTransport((200, _json(payload))))
    assert client.decision(123)["주문"] == "주문 글"
    assert [(row["구분"], row["이름"]) for row in client.details(123)] == [
        ("피심정보", "가"),
        ("각주", "1"),
        ("각주", "2"),
    ]


def test_a_group_in_an_unknown_shape_is_invalid_response() -> None:
    decision = {"결정문일련번호": "123", "피심정보": ["가"]}
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport((200, _json(decision)))).details(123)
    assert exc.value.code == "invalid-response"
