"""국가법령정보 재결·해석 프리셋 테스트 — 가짜 전송만 쓴다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, MissingApiKeyError, RateLimiter
from automaticrest.collect.presets.law_rulings import (
    KEY_ENV_VAR,
    SERVICES,
    TARGETS,
    RulingClient,
    collect_rulings,
)

TEST_OC = "ruling-oc-1234567890"
MASK = "****"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


def _record(target: str, item_id: int = 21822) -> dict[str, Any]:
    service = SERVICES[target]
    values: dict[str, Any] = {}
    for index, name in enumerate(service.fields, 1):
        if name == service.number:
            values[name] = item_id
        elif name in service.main_fields:
            values[name] = f"{name} 원문"
        else:
            values[name] = f"{name}-{index}"
    return values


class FakeTransport:
    """준비한 응답을 순서대로 돌려주고 요청 주소를 남긴다."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        if not self._responses:
            raise AssertionError("준비하지 않은 추가 요청")
        return self._responses.pop(0)


def _client(transport: FakeTransport, oc: str = TEST_OC) -> RulingClient:
    return RulingClient(oc, transport=transport, limiter=RateLimiter(0.0))


def _ruling(client: RulingClient, target: str, item_id: int | str) -> dict[str, str]:
    row = client.ruling(target, item_id)
    assert row is not None
    return row


def test_targets_and_field_order_match_the_guides() -> None:
    assert TARGETS == ("moelCgmExpc", "molitCgmExpc", "ttSpecialDecc", "kmstSpecialDecc")
    assert SERVICES["moelCgmExpc"].number == "법령해석일련번호"
    assert SERVICES["molitCgmExpc"].fields[:4] == (
        "법령해석일련번호",
        "대분류",
        "중분류",
        "소분류",
    )
    assert SERVICES["ttSpecialDecc"].number == "특별행정심판재결례일련번호"
    assert SERVICES["kmstSpecialDecc"].excluded == frozenset({"해양사고관련자", "심판관"})


@pytest.mark.parametrize("target", TARGETS)
def test_request_shape_and_output_column_order(target: str) -> None:
    record = _record(target)
    transport = FakeTransport([_json({"unknown-wrapper": {"rows": [record]}})])
    row = _ruling(_client(transport), target, 21822)

    query = _query(transport.urls[0])
    assert transport.urls[0].startswith("https://www.law.go.kr/DRF/lawService.do?")
    assert query["OC"] == [TEST_OC]
    assert query["target"] == [target]
    assert query["ID"] == ["21822"]
    assert query["type"] == ["JSON"]
    assert list(row) == ["대상", *SERVICES[target].fields, "본문상태", "출처"]
    assert row["대상"] == target
    assert row["출처"] == "법제처 국가법령정보센터"


@pytest.mark.parametrize("target", ["law", "", " MOELCGMEXPC ", None])
def test_wrong_target_stops_before_sending(target: object) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _ruling(_client(transport), target, 1)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize("item_id", [0, -1, True, 1.5, "", "abc", "\uff12\uff13"])
def test_wrong_item_number_stops_before_sending(item_id: object) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _ruling(_client(transport), "moelCgmExpc", item_id)  # type: ignore[arg-type]
    assert transport.urls == []


@pytest.mark.parametrize(
    "wrap",
    [
        lambda row: {"anything": row},
        lambda row: {"anything": [row]},
        lambda row: {"anything": {"deeper": [[row]]}},
        lambda row: [row],
    ],
)
def test_record_is_found_in_different_shapes(wrap: Callable[[dict[str, Any]], object]) -> None:
    record = _record("moelCgmExpc")
    transport = FakeTransport([_json(wrap(record))])
    row = _ruling(_client(transport), "moelCgmExpc", "021822")
    assert row["법령해석일련번호"] == "21822"
    assert row["안건명"] == record["안건명"]


def test_fields_split_across_wrapper_objects_are_not_lost() -> None:
    record = _record("moelCgmExpc")
    first = {"법령해석일련번호": record["법령해석일련번호"], "안건명": record["안건명"]}
    second = {"회답": record["회답"], "이유": record["이유"]}
    transport = FakeTransport([_json({"outer": [first, {"inner": second}]})])
    row = _ruling(_client(transport), "moelCgmExpc", 21822)
    assert row["안건명"] == record["안건명"]
    assert row["회답"] == record["회답"]
    assert row["이유"] == record["이유"]


def test_text_parts_keep_their_text_and_join_with_line_breaks() -> None:
    record = _record("moelCgmExpc")
    record["질의요지"] = [" 첫째 ", ["둘째", "셋째"], ""]
    transport = FakeTransport([_json({"moelCgmExpc": record})])
    row = _ruling(_client(transport), "moelCgmExpc", 21822)
    assert row["질의요지"] == " 첫째 \n둘째\n셋째\n"


@pytest.mark.parametrize("value", [{"x": "y"}, ["ok", 1], [["ok"], [2]], 3, True])
def test_wrong_field_shape_is_invalid_response(value: object) -> None:
    record = _record("moelCgmExpc")
    record["질의요지"] = value
    transport = FakeTransport([_json({"moelCgmExpc": record})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_missing_and_null_fields_become_empty_strings() -> None:
    transport = FakeTransport([_json({"x": {"법령해석일련번호": 21822, "안건명": None}})])
    row = _ruling(_client(transport), "moelCgmExpc", 21822)
    assert row["안건명"] == ""
    assert row["회답"] == ""
    assert row["데이터기준일시"] == ""


def test_unknown_fields_are_kept_in_their_own_columns() -> None:
    record = _record("moelCgmExpc")
    record["추가필드"] = ["가", "나"]
    transport = FakeTransport([_json({"x": record})])
    row = _ruling(_client(transport), "moelCgmExpc", 21822)
    assert row["추가필드"] == "가\n나"
    assert list(row)[-3:] == ["추가필드", "본문상태", "출처"]


@pytest.mark.parametrize("target", TARGETS)
def test_main_text_state(target: str) -> None:
    record = _record(target)
    for name in SERVICES[target].main_fields:
        record[name] = "본문"
    transport = FakeTransport([_json({target: record})])
    assert _ruling(_client(transport), target, 21822)["본문상태"] == "있음"

    for name in SERVICES[target].main_fields:
        record[name] = " \n "
    transport = FakeTransport([_json({target: record})])
    assert _ruling(_client(transport), target, 21822)["본문상태"] == "없음"


def test_personal_fields_never_reach_the_row() -> None:
    record = _record("kmstSpecialDecc")
    record["해양사고관련자"] = {"bad": TEST_OC}
    record["심판관"] = [TEST_OC]
    transport = FakeTransport([_json({"kmstSpecialDecc": record})])
    row = _ruling(_client(transport), "kmstSpecialDecc", 21822)
    assert "해양사고관련자" not in row
    assert "심판관" not in row
    assert TEST_OC not in json.dumps(row, ensure_ascii=False)


def test_personal_fields_do_not_reach_an_error() -> None:
    record = _record("kmstSpecialDecc")
    record["해양사고관련자"] = TEST_OC
    record["심판관"] = TEST_OC
    record["질의요지"] = {"bad": TEST_OC}
    transport = FakeTransport([_json({"kmstSpecialDecc": record})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "kmstSpecialDecc", 21822)
    assert TEST_OC not in str(info.value)


def test_wrong_returned_number_is_invalid_response() -> None:
    record = _record("moelCgmExpc", 21823)
    transport = FakeTransport([_json({"x": record})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_wrong_key_answer_is_an_api_error_and_is_masked() -> None:
    payload = {"result": "error", "msg": f"bad key {TEST_OC}"}
    transport = FakeTransport([_json(payload)])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "access-denied"
    assert TEST_OC not in str(info.value)
    assert MASK in str(info.value)


@pytest.mark.parametrize("body", [b"<html>bad</html>", b"not json", b"null"])
def test_unreadable_answer_is_an_api_error(body: bytes) -> None:
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_json_without_named_fields_is_an_api_error() -> None:
    transport = FakeTransport([_json({"unexpected": {"value": "text"}})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_explicit_empty_target_means_missing_item() -> None:
    transport = FakeTransport([_json({"moelCgmExpc": []})])
    assert _client(transport).ruling("moelCgmExpc", 21822) is None


def test_row_list_with_junk_is_not_silently_ignored() -> None:
    record = _record("moelCgmExpc")
    transport = FakeTransport([_json({"moelCgmExpc": [record, "junk"]})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_conflicting_duplicate_fields_are_not_silently_dropped() -> None:
    first = _record("moelCgmExpc")
    second = dict(first)
    second["안건명"] = "다른 안건"
    transport = FakeTransport([_json({"moelCgmExpc": [first, second]})])
    with pytest.raises(ApiError) as info:
        _ruling(_client(transport), "moelCgmExpc", 21822)
    assert info.value.code == "invalid-response"


def test_secret_is_masked_in_rows() -> None:
    record = _record("moelCgmExpc")
    record["안건명"] = f"before {TEST_OC} after"
    transport = FakeTransport([_json({"x": record})])
    row = _ruling(_client(transport), "moelCgmExpc", 21822)
    assert row["안건명"] == f"before {MASK} after"


def test_missing_key_stops_before_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    transport = FakeTransport([])
    with pytest.raises(MissingApiKeyError):
        RulingClient(transport=transport, limiter=RateLimiter(0.0))


def test_collect_deduplicates_and_continues_after_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _record("moelCgmExpc", 1)
    second = _record("moelCgmExpc", 3)
    transport = FakeTransport(
        [
            _json({"moelCgmExpc": [first]}),
            _json({"moelCgmExpc": []}),
            _json({"moelCgmExpc": second}),
        ]
    )
    path = collect_rulings(
        tmp_path,
        "moelCgmExpc",
        ["001", 1, 2, 3],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path == tmp_path / "moelCgmExpc.csv"
    assert path.exists()
    assert len(transport.urls) == 3
    assert "2" in capsys.readouterr().err


def test_collect_wrong_or_empty_ids_stop_before_sending(tmp_path: Path) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_rulings(tmp_path, "moelCgmExpc", [], oc=TEST_OC, transport=transport)
    with pytest.raises(ValueError):
        collect_rulings(tmp_path, "moelCgmExpc", [1, "bad"], oc=TEST_OC, transport=transport)
    assert transport.urls == []


def test_collect_masks_key_in_the_csv(tmp_path: Path) -> None:
    record = _record("moelCgmExpc", 1)
    record["안건명"] = TEST_OC
    transport = FakeTransport([_json({"x": record})])
    path = collect_rulings(
        tmp_path,
        "moelCgmExpc",
        [1],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    text = path.read_text(encoding="utf-8-sig")
    assert TEST_OC not in text
    assert MASK in text


def test_each_request_waits_for_the_limiter() -> None:
    """요청마다 간격 제한을 거친다."""
    waits: list[int] = []

    class Counting(RateLimiter):
        def wait(self) -> None:
            waits.append(1)

    body = json.dumps({"x": {"법령해석일련번호": "1", "회답": "가"}}).encode()
    client = RulingClient(
        "made-up-oc", transport=lambda url, timeout: (200, body), limiter=Counting()
    )
    client.ruling("moelCgmExpc", 1)
    client.ruling("moelCgmExpc", 1)
    assert len(waits) == 2
