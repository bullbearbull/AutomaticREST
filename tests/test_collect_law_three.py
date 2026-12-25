import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_three import LawThreeClient, collect_law_three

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


def _article(number: str, **changes: Any) -> dict[str, Any]:
    row = {
        "조번호": number,
        "조가지번호": "00",
        "조제목": f"조 {number}",
        "조내용": f"내용 {number}",
    }
    row.update(changes)
    return row


def _payload(laws: object, *, exists: str = "Y") -> dict[str, Any]:
    return {
        "기본정보": {
            "법령ID": "001234",
            "법령일련번호": "0001",
            "법령명": f"{KEY} 법률",
            "시행일자": "20260101",
            "삼단비교존재여부": exists,
        },
        "위임조문삼단비교": {"법률조문": laws},
    }


def _client(transport: FakeTransport) -> LawThreeClient:
    return LawThreeClient(KEY, transport=transport, limiter=RateLimiter(0.0))


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def test_links_rule_under_decree_direct_rule_and_empty_article() -> None:
    rule_under = _article("0002", 하위법령명="시행규칙")
    direct = _article("0003")
    laws = [
        _article(
            "0001",
            시행령조문=_article("01", 시행규칙조문목록={"시행규칙조문": rule_under}),
            시행규칙조문목록={"시행규칙조문": direct},
        ),
        _article("0002"),
    ]
    transport = FakeTransport((200, _json(_payload(laws))))
    rows = _client(transport).links("001234")

    assert [row["하위구분"] for row in rows] == ["시행령", "시행규칙", "시행규칙", ""]
    assert rows[1]["상위시행령조번호"] == "01"
    assert rows[2]["상위시행령조번호"] == ""
    assert rows[1]["하위법령명"] == "시행규칙"
    assert rows[3]["법률조번호"] == "0002"
    assert [row["순서"] for row in rows] == [1, 2, 3, 4]
    assert all(row["출처"] == "법제처 국가법령정보센터" for row in rows)
    assert KEY not in json.dumps(rows, ensure_ascii=False)
    assert _query(transport.urls[0]) == {
        "OC": [KEY],
        "target": ["thdCmp"],
        "ID": ["001234"],
        "knd": ["2"],
        "type": ["JSON"],
    }


def test_no_view_is_empty_list() -> None:
    rows = _client(FakeTransport((200, _json(_payload([], exists="N"))))).links("001234")
    assert rows == []


@pytest.mark.parametrize("empty", [None, "", {}])
def test_an_empty_place_for_lower_articles_is_no_article(empty: object) -> None:
    laws = [_article("1", 시행령조문=empty, 시행규칙조문목록=empty)]
    rows = _client(FakeTransport((200, _json(_payload(laws))))).links("001234")
    assert [(row["법률조번호"], row["하위구분"]) for row in rows] == [("1", "")]


def test_single_objects_replace_each_list() -> None:
    law = _article("1", 시행령조문=_article("2", 시행규칙조문목록={"시행규칙조문": _article("3")}))
    rows = _client(FakeTransport((200, _json(_payload(law))))).links("001234")
    assert [row["하위구분"] for row in rows] == ["시행령", "시행규칙"]


def test_a_rule_can_stand_right_beside_the_decree() -> None:
    laws = [
        _article("1", 시행령조문=_article("2", 법령명="가상법 시행령")),
        _article("1", 시행규칙조문=_article("3", 법령명="가상법 시행규칙")),
        _article("4", 시행령조문=_article("5"), 시행규칙조문=_article("6")),
    ]
    payload = {"LspttnThdCmpLawXService": _payload(laws)}
    rows = _client(FakeTransport((200, _json(payload)))).links("001234")
    assert [(row["법률조번호"], row["하위구분"], row["하위조번호"]) for row in rows] == [
        ("1", "시행령", "2"),
        ("1", "시행규칙", "3"),
        ("4", "시행령", "5"),
        ("4", "시행규칙", "6"),
    ]
    assert rows[1]["하위법령명"] == "가상법 시행규칙"
    assert rows[3]["상위시행령조번호"] == ""


def test_unknown_article_shape_is_invalid_response() -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport((200, _json(_payload([{"unknown": "value"}]))))).links("001234")
    assert exc.value.code == "invalid-response"


@pytest.mark.parametrize(
    "response",
    [
        (200, b"<html>wrong</html>"),
        (200, b"not json"),
        (200, _json({"result": "error", "msg": f"bad {KEY}"})),
        (200, _json({"x": {"other": "value"}})),
    ],
)
def test_bad_answers_are_api_errors_and_mask_key(response: tuple[int, bytes]) -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport(response)).links("001234")
    assert KEY not in str(exc.value)


def test_collect_deduplicates_and_writes_csv(tmp_path: Path) -> None:
    transport = FakeTransport((200, _json(_payload([_article("1")]))))
    path = collect_law_three(
        tmp_path, ["001234", "001234"], oc=KEY, transport=transport, limiter=RateLimiter(0.0)
    )
    assert path.name == "law_three.csv"
    assert path.is_file()
    assert len(transport.urls) == 1


@pytest.mark.parametrize("ids", [[], [""], ["123"], "001234"])
def test_wrong_ids_stop_before_request(ids: Any, tmp_path: Path) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        collect_law_three(tmp_path, ids, oc=KEY, transport=transport, limiter=RateLimiter(0.0))
    assert transport.urls == []


@pytest.mark.parametrize(
    "law",
    [
        _article("1", 시행령조문목록={"시행령조문": _article("2")}),
        _article("1", 시행령조문=_article("2", 시행규칙조문=_article("3"))),
    ],
)
def test_an_article_in_an_unknown_place_is_invalid_response(law: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as exc:
        _client(FakeTransport((200, _json(_payload([law]))))).links("001234")
    assert exc.value.code == "invalid-response"
