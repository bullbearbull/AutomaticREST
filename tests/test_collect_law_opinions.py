import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_opinions import (
    FIELDS,
    LawOpinionClient,
    collect_law_opinions,
)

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


def _decision(target: str, **changes: Any) -> dict[str, Any]:
    row = {name: f"{name} 값" for name in FIELDS[target]}
    row[FIELDS[target][0]] = "000123"
    row.update(changes)
    return row


def _client(transport: FakeTransport) -> LawOpinionClient:
    return LawOpinionClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


@pytest.mark.parametrize("target", ["expc", "decc"])
def test_text_keeps_field_order_source_unknown_fields_and_masks_key(target: str) -> None:
    decision = _decision(target, 안건명=f"{KEY} 포함", 사건명=f"{KEY} 포함", 알수없음=None)
    transport = FakeTransport((200, _json({"wrapper": [decision]})))
    row = _client(transport).text(target, "123")

    assert list(row)[: len(FIELDS[target])] == list(FIELDS[target])
    assert row[FIELDS[target][0]] == "000123"
    assert row["출처"] == "법제처 국가법령정보센터"
    assert row["알수없음"] == ""
    assert KEY not in json.dumps(row, ensure_ascii=False)
    assert _query(transport.urls[0]) == {
        "OC": [KEY],
        "target": [target],
        "ID": ["123"],
        "type": ["JSON"],
    }


def test_body_status_for_expc_and_decc() -> None:
    expc = _client(
        FakeTransport((200, _json({"x": _decision("expc", 회답=" ", 이유="있음")})))
    ).text("expc", 123)
    decc = _client(
        FakeTransport((200, _json({"x": _decision("decc", 주문=None, 이유=["첫 줄", " "])})))
    ).text("decc", 123)
    empty = _client(
        FakeTransport((200, _json({"x": _decision("decc", 주문=" ", 이유=None)})))
    ).text("decc", 123)

    assert expc["본문상태"] == "없음"
    assert decc["본문상태"] == "있음"
    assert empty["본문상태"] == "없음"


def test_single_object_response_is_accepted() -> None:
    row = _client(FakeTransport((200, _json(_decision("expc"))))).text("expc", "123")
    assert row["법령해석례일련번호"] == "000123"


def test_wrong_target_stops_before_request() -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        _client(transport).text("other", 1)
    assert transport.urls == []


def test_number_mismatch_is_invalid_response() -> None:
    transport = FakeTransport((200, _json({"x": _decision("expc", 법령해석례일련번호="124")})))
    with pytest.raises(ApiError) as exc:
        _client(transport).text("expc", "123")
    assert exc.value.code == "invalid-response"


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
        _client(FakeTransport(response)).text("expc", 123)
    assert KEY not in str(exc.value)


def test_non_200_status_is_api_error_and_masks_key() -> None:
    response = (500, _json({"result": "error", "msg": f"failed {KEY}"}))
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport(response)).text("decc", 123)
    assert KEY not in str(exc.value)


@pytest.mark.parametrize("target", ["expc", "decc"])
def test_collect_deduplicates_and_writes_target_csv(target: str, tmp_path: Path) -> None:
    transport = FakeTransport(
        (200, _json({"x": _decision(target)})),
        (200, _json({"x": _decision(target, **{FIELDS[target][0]: "456"})})),
    )
    path = collect_law_opinions(
        tmp_path,
        target,
        ["123", "000123", 456],
        oc=KEY,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path.name == f"{target}_texts.csv"
    assert path.is_file()
    assert len(transport.urls) == 2


@pytest.mark.parametrize("ids", [[], [""], ["abc"], [True], "123"])
def test_wrong_id_lists_stop_before_request(ids: Any, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_law_opinions(
            tmp_path, "expc", ids, oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        )
    assert transport.urls == []


def test_collect_wrong_target_stops_before_request(tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_law_opinions(
            tmp_path, "other", [1], oc=KEY, transport=transport, limiter=RateLimiter(0.0)
        )
    assert transport.urls == []
