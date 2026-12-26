"""위원회 결정문 프리셋 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiConnectionError, ApiError, RateLimiter
from automaticrest.collect.presets.law_committees import (
    FIELDS,
    KEY_ENV_VAR,
    PERSON_FIELDS,
    SOURCE,
    TARGETS,
    CommitteeClient,
    collect_committees,
)

TEST_OC = "committee-oc-1234567890"
MASK = "****"


def _json(payload: object, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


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
    """URL이 들어간 예외를 내어 오류 가리기를 검증한다."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        raise RuntimeError(f"전송 실패 {url}")


def _client(transport: FakeTransport | RaisingTransport, oc: str = TEST_OC) -> CommitteeClient:
    return CommitteeClient(oc, transport=transport, limiter=RateLimiter(0.0))


def _payload(target: str, **fields: Any) -> dict[str, Any]:
    return {"unknownOuter": [{"anotherWrapper": {"결정문일련번호": 9907, **fields}}]}


def test_constants_cover_all_five_committees() -> None:
    assert TARGETS == ("ppc", "nlrc", "fsc", "nhrck", "acr")
    assert FIELDS["ppc"][0] == "결정문일련번호"
    assert FIELDS["nlrc"][-2:] == ("각주번호", "각주내용")
    assert FIELDS["fsc"][-2:] == ("각주번호", "각주내용")
    assert "위원정보" in FIELDS["nhrck"]
    assert "의결문" in FIELDS["acr"]
    assert SOURCE == "법제처 국가법령정보센터"


def test_request_url_and_nested_field_lookup() -> None:
    transport = FakeTransport([_json(_payload("ppc", 기관명="개인정보보호위원회"))])
    row = _client(transport).decision(" ppc ", "0009907")

    query = _query(transport.urls[0])
    assert transport.urls[0].startswith("https://www.law.go.kr/DRF/lawService.do?")
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["ppc"]
    assert query["ID"] == ["9907"]
    assert query["type"] == ["JSON"]
    assert row["대상"] == "ppc"
    assert row["기관명"] == "개인정보보호위원회"
    assert row["출처"] == SOURCE


def test_oc_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "env-committee-oc")
    transport = FakeTransport([_json(_payload("ppc", 기관명="위원회"))])
    CommitteeClient(transport=transport, limiter=RateLimiter(0.0)).decision("ppc", 1)
    assert _query(transport.urls[0])["OC"] == ["env-committee-oc"]


def test_repr_masks_the_key() -> None:
    transport = FakeTransport([])
    assert TEST_OC not in repr(_client(transport))
    assert MASK in repr(_client(transport))


@pytest.mark.parametrize("target", ["", "unknown", "PCC"])
def test_wrong_target_stops_before_sending(target: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).decision(target, 1)
    assert transport.urls == []


@pytest.mark.parametrize("item_id", [0, -1, True, 1.5, "", "  ", "12x", "\uff11", "0", "000"])
def test_wrong_id_stops_before_sending(item_id: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).decision("ppc", item_id)
    assert transport.urls == []


@pytest.mark.parametrize("target", TARGETS)
def test_missing_and_null_fields_become_empty_and_people_are_removed(target: str) -> None:
    person_fields = {field: f"비공개 {field}" for field in PERSON_FIELDS}
    transport = FakeTransport(
        [
            _json(
                _payload(
                    target, 기관명="위원회", 결정=None, unknownField="  그대로  ", **person_fields
                )
            )
        ]
    )

    row = _client(transport).decision(target, 7)

    assert row["대상"] == target
    assert row["기관명"] == "위원회"
    assert row["출처"] == SOURCE
    for field in FIELDS[target]:
        if field not in PERSON_FIELDS and field not in ("각주번호", "각주내용"):
            assert field in row
    assert row["unknownField"] == "  그대로  "
    assert not PERSON_FIELDS.intersection(row)
    assert all(value not in row.values() for value in person_fields.values())


def test_null_and_missing_values_are_empty_strings() -> None:
    transport = FakeTransport([_json(_payload("ppc", 결정=None))])
    row = _client(transport).decision("ppc", 1)
    assert row["결정"] == ""
    assert row["안건명"] == ""


def test_single_object_can_replace_a_one_item_list() -> None:
    transport = FakeTransport([_json([{"기관명": "위원회"}])])
    assert _client(transport).decision("ppc", 1)["기관명"] == "위원회"


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>not json</body></html>",
        b"not json",
        _json({"unknown": "field"})[1],
        _json([])[1],
    ],
)
def test_unreadable_or_fieldless_json_is_an_api_error(body: bytes) -> None:
    transport = FakeTransport([(200, body)])
    with pytest.raises(ApiError) as caught:
        _client(transport).decision("ppc", 1)
    assert caught.value.code == "invalid-response"


def test_wrong_key_response_is_masked() -> None:
    transport = FakeTransport(
        [_json({"result": "fail", "msg": f"bad key {TEST_OC} and {urllib.parse.quote(TEST_OC)}"})]
    )
    with pytest.raises(ApiError) as caught:
        _client(transport).decision("ppc", 1)
    assert caught.value.code == "access-denied"
    assert TEST_OC not in str(caught.value)
    assert urllib.parse.quote(TEST_OC) not in str(caught.value)
    assert MASK in str(caught.value)


def test_transport_error_masks_the_key() -> None:
    transport = RaisingTransport()
    with pytest.raises(ApiConnectionError) as caught:
        _client(transport).decision("ppc", 1)
    assert TEST_OC not in str(caught.value)
    assert MASK in str(caught.value)


def test_key_inside_fields_is_masked_but_text_is_otherwise_unchanged() -> None:
    transport = FakeTransport(
        [
            _json(
                _payload(
                    "ppc",
                    기관명=f"앞 {TEST_OC} 뒤",
                    unknownField={"nested": TEST_OC},
                    신청인=TEST_OC,
                    대상="위조",
                    출처="위조",
                )
            )
        ]
    )
    row = _client(transport).decision("ppc", 1)
    assert row["대상"] == "ppc"
    assert row["출처"] == SOURCE
    assert row["기관명"] == f"앞 {MASK} 뒤"
    assert row["unknownField"] == {"nested": MASK}
    assert "신청인" not in row
    assert TEST_OC not in json.dumps(row, ensure_ascii=False)


def test_footnotes_are_joined_one_per_line() -> None:
    transport = FakeTransport(
        [
            _json(
                _payload(
                    "nlrc",
                    각주번호=["1", 2],
                    각주내용=["첫 번째 각주", "  두 번째 각주  "],
                )
            )
        ]
    )
    row = _client(transport).decision("nlrc", 1)
    assert row["각주"] == "1 첫 번째 각주\n2   두 번째 각주  "
    assert "각주번호" not in row
    assert "각주내용" not in row


def test_single_footnote_objects_are_wrapped() -> None:
    transport = FakeTransport([_json(_payload("fsc", 각주번호=7, 각주내용="하나"))])
    row = _client(transport).decision("fsc", 1)
    assert row["각주"] == "7 하나"


def test_footnote_length_mismatch_is_an_api_error() -> None:
    transport = FakeTransport([_json(_payload("nlrc", 각주번호=["1", "2"], 각주내용=["하나"]))])
    with pytest.raises(ApiError) as caught:
        _client(transport).decision("nlrc", 1)
    assert caught.value.code == "invalid-response"


def test_collect_deduplicates_ids_and_writes_the_named_csv(tmp_path: Path) -> None:
    transport = FakeTransport(
        [
            _json(_payload("ppc", 결정문일련번호=2, 안건명="둘")),
            _json(_payload("ppc", 결정문일련번호=1, 안건명="하나")),
        ]
    )
    path = collect_committees(
        tmp_path,
        "ppc",
        [2, 1, 2, "0001"],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    assert path == tmp_path / "ppc_decisions.csv"
    assert [_query(url)["ID"][0] for url in transport.urls] == ["2", "1"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["안건명"] for row in rows] == ["둘", "하나"]
    assert {row["출처"] for row in rows} == {SOURCE}


def test_collect_masks_the_key_in_the_file(tmp_path: Path) -> None:
    transport = FakeTransport(
        [
            _json(
                _payload(
                    "ppc", 안건명=f"사건 {TEST_OC}", 신청인="비공개 이름", 위원서명="비공개 서명"
                )
            )
        ]
    )
    path = collect_committees(
        tmp_path,
        "ppc",
        [1],
        oc=TEST_OC,
        transport=transport,
        limiter=RateLimiter(0.0),
    )
    text = path.read_text(encoding="utf-8-sig")
    assert TEST_OC not in text
    assert MASK in text
    assert "비공개 이름" not in text
    assert "비공개 서명" not in text
    assert "신청인" not in text
    assert "위원서명" not in text


@pytest.mark.parametrize("ids", [[], [1, "bad"], [0], "12"])
def test_collect_rejects_bad_ids_before_sending(tmp_path: Path, ids: Any) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_committees(
            tmp_path,
            "ppc",
            ids,
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []


def test_collect_rejects_wrong_target_before_sending(tmp_path: Path) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        collect_committees(
            tmp_path,
            "wrong",
            [1],
            oc=TEST_OC,
            transport=transport,
            limiter=RateLimiter(0.0),
        )
    assert transport.urls == []
