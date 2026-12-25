"""법령 위임 관계를 가짜 응답으로 확인한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path

import pytest

from automaticrest.collect.client import ApiConnectionError, ApiError, RateLimiter
from automaticrest.collect.presets.law_delegated import LawDelegatedClient, collect_law_delegated

OC = "fake-delegated-oc"
LAW = {"법령ID": "001234", "법령명": "가나다법", "법령일련번호": 12345}
FIELDS = (
    "법령일련번호",
    "법령명",
    "법령ID",
    "공포일자",
    "공포번호",
    "시행일자",
    "조문번호",
    "조문가지번호",
    "조문제목",
    "위임구분",
    "링크텍스트",
    "라인텍스트",
    "조항호목",
    "위임법령일련번호",
    "위임법령제목",
    "위임법령조문번호",
    "위임법령조문가지번호",
    "위임법령조문제목",
    "위임행정규칙일련번호",
    "위임행정규칙제목",
    "위임자치법규일련번호",
    "위임자치법규제목",
    "위임규정일련번호",
    "위임규정제목",
    "조약일련번호",
    "조약제목",
    "위임법령후보수",
    "출처",
)


class FakeTransport:
    """응답을 돌려주고 요청 주소를 기록한다."""

    def __init__(self, body: object, *, status: int = 200) -> None:
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.status, self.body


def _answer(*units: dict[str, object], law: dict[str, object] | None = None) -> dict[str, object]:
    """법령 하나의 응답. 조문이 하나면 목록이 아니라 객체로 온다."""
    given: object = units[0] if len(units) == 1 else list(units)
    return {"lsDelegated": {"법령": {"법령정보": law or LAW, "위임조문정보": given}}}


def _unit(number: str, link: object, **article: str) -> dict[str, object]:
    return {"조정보": {"조문번호": number, **article}, "위임정보": link}


ONE_LINK = _unit("1", {"위임구분": "시행령", "위임법령제목": "가나다령"})


def _client(transport: FakeTransport) -> LawDelegatedClient:
    return LawDelegatedClient(OC, transport=transport, limiter=RateLimiter(0))


def test_each_link_carries_its_law_and_article() -> None:
    decree = {
        "위임구분": "시행령",
        "위임법령일련번호": "777",
        "위임법령제목": "가나다령",
        "위임법령조문정보": [
            {"위임법령조문번호": "5", "링크텍스트": "  원문 그대로  ", "조항호목": "제1조제1항"},
            {"위임법령조문번호": "6", "위임법령조문가지번호": "2"},
        ],
    }
    rule = {
        "위임행정규칙조문정보": {"위임행정규칙일련번호": "888", "위임행정규칙제목": "가나다규칙"}
    }
    payload = _answer(
        _unit("1", [decree, rule], 조문제목="첫째"),
        _unit("2", {"위임구분": "조약", "조약제목": "가나다조약"}, 조문가지번호="3"),
        law={**LAW, "공포일자": "20260101", "소관부처": {"content": "가나다부"}},
    )
    transport = FakeTransport(payload)
    rows = _client(transport).links("001234")
    assert [(row["조문번호"], row["조문가지번호"], row["조문제목"]) for row in rows] == [
        ("1", "", "첫째"),
        ("1", "", "첫째"),
        ("1", "", "첫째"),
        ("2", "3", ""),
    ]
    assert [(row["위임법령일련번호"], row["위임법령조문번호"]) for row in rows] == [
        ("777", "5"),
        ("777", "6"),
        ("", ""),
        ("", ""),
    ]
    assert rows[0]["링크텍스트"] == "  원문 그대로  "
    assert rows[1]["위임법령조문가지번호"] == "2"
    assert (rows[2]["위임행정규칙일련번호"], rows[2]["위임행정규칙제목"]) == ("888", "가나다규칙")
    assert rows[3]["조약제목"] == "가나다조약"
    for row in rows:
        assert tuple(row) == FIELDS
        assert all(row[key] == value for key, value in LAW.items())
        assert row["공포일자"] == "20260101"
        assert row["출처"] == "법제처 국가법령정보센터"
    url = urllib.parse.urlsplit(transport.urls[0])
    assert url.scheme == "https" and url.netloc == "www.law.go.kr"
    assert url.path == "/DRF/lawService.do"
    assert urllib.parse.parse_qs(url.query) == {
        "OC": [OC],
        "target": ["lsDelegated"],
        "ID": ["001234"],
        "type": ["JSON"],
    }


def test_a_law_and_a_rule_in_one_link_do_not_mix() -> None:
    both = {
        "위임구분": "시행령",
        "위임법령제목": "가나다령",
        "위임행정규칙조문정보": [{"위임행정규칙제목": "가나다규칙"}],
        "위임법령조문정보": {"위임법령조문번호": "5"},
    }
    rows = _client(FakeTransport(_answer(_unit("1", both)))).links("001234")
    assert [(row["위임법령제목"], row["위임행정규칙제목"]) for row in rows] == [
        ("", "가나다규칙"),
        ("가나다령", ""),
    ]


def test_an_article_that_may_belong_to_several_laws_names_them_all() -> None:
    several = {
        "위임구분": ["시행규칙", "시행규칙"],
        "위임법령일련번호": ["777", "888"],
        "위임법령제목": ["가나다규칙", "라마바규칙"],
        "위임법령조문정보": [{"위임법령조문번호": number} for number in ("5", "6", "7")],
    }
    one = {"위임구분": "시행령", "위임법령제목": "가나다령", "위임법령조문정보": {}}
    rows = _client(FakeTransport(_answer(_unit("1", [several, one])))).links("001234")
    assert [row["위임법령후보수"] for row in rows] == [2, 2, 2, 1]
    assert [row["위임법령조문번호"] for row in rows[:3]] == ["5", "6", "7"]
    assert {row["위임구분"] for row in rows[:3]} == {"시행규칙"}
    assert {row["위임법령제목"] for row in rows[:3]} == {"가나다규칙 | 라마바규칙"}
    assert {row["위임법령일련번호"] for row in rows[:3]} == {"777 | 888"}


def test_no_links_and_missing_law() -> None:
    for given in ({"법령정보": LAW}, {"법령정보": LAW, "위임조문정보": []}):
        answer = {"lsDelegated": {"법령": given}}
        assert _client(FakeTransport(answer)).links("001234") == []
    bodies: list[object] = [
        {"Law": "일치하는 법령이 없습니다."},
        {"lsDelegated": {"법령": {}}},
        [LAW],
    ]
    for body in bodies:
        with pytest.raises(ApiError) as error:
            _client(FakeTransport(body)).links("001234")
        assert error.value.code == "invalid-response"


@pytest.mark.parametrize(
    "unit",
    [
        {"위임정보": {"위임법령제목": "가나다령"}},
        _unit("1", "글"),
        _unit("1", {"위임법령제목": {"content": "가나다령"}}),
        _unit("1", {"위임법령조문정보": [["글"]]}),
    ],
)
def test_unknown_shapes_are_errors(unit: dict[str, object]) -> None:
    with pytest.raises(ApiError) as error:
        _client(FakeTransport(_answer(unit))).links("001234")
    assert error.value.code == "invalid-response"


@pytest.mark.parametrize(
    "body,status",
    [
        (b"<html>", 200),
        ({"result": "외부응답원문", "msg": OC}, 200),
        ({"result": "외부응답원문", "msg": OC}, 403),
    ],
)
def test_invalid_responses_do_not_echo_service_text(body: object, status: int) -> None:
    with pytest.raises(ApiError) as error:
        _client(FakeTransport(body, status=status)).links("001234")
    assert OC not in str(error.value)
    assert "외부응답원문" not in str(error.value)
    assert error.value.status == status


def test_source_key_is_masked_in_rows() -> None:
    transport = FakeTransport(_answer(_unit("1", {"위임법령제목": f"앞 {OC} 뒤"})))
    client = _client(transport)
    assert OC not in repr(client)
    assert client.links("001234")[0]["위임법령제목"] == "앞 **** 뒤"


def test_collect_deduplicates_and_writes_csv(tmp_path: Path) -> None:
    transport = FakeTransport(_answer(ONE_LINK))
    path = collect_law_delegated(
        tmp_path, ["001234", "001234", "005678"], oc=OC, transport=transport, limiter=RateLimiter(0)
    )
    assert path == tmp_path / "law_delegated.csv"
    assert [
        urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ID"][0] for url in transport.urls
    ] == ["001234", "005678"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert tuple(reader.fieldnames or []) == FIELDS
        assert [row["위임법령제목"] for row in reader] == ["가나다령", "가나다령"]


@pytest.mark.parametrize(
    "ids", [[], ["001234", "1234"], ["\uff11\uff12\uff13\uff14\uff15\uff16"], ["00123a"]]
)
def test_invalid_ids_rejected_before_fetch(tmp_path: Path, ids: list[str]) -> None:
    transport = FakeTransport(_answer(ONE_LINK))
    with pytest.raises(ValueError):
        collect_law_delegated(tmp_path, ids, oc=OC, transport=transport)
    assert transport.urls == []
    assert not (tmp_path / "law_delegated.csv").exists()


def test_transport_error_masks_key() -> None:
    def transport(url: str, timeout: float) -> tuple[int, bytes]:
        raise ApiConnectionError(f"가짜 전송 오류: {url}")

    client = LawDelegatedClient(OC, transport=transport, limiter=RateLimiter(0))
    with pytest.raises(ApiConnectionError) as error:
        client.links("001234")
    assert OC not in str(error.value)
    assert "****" in str(error.value)


def test_client_rejects_invalid_id() -> None:
    transport = FakeTransport(_answer(ONE_LINK))
    with pytest.raises(ValueError):
        _client(transport).links("not-an-id")
    assert transport.urls == []
