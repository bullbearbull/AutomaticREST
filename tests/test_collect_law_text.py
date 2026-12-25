"""국가법령정보 법령 전문 프리셋의 테스트 — 가짜 전송만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from automaticrest.collect.client import ApiError, RateLimiter
from automaticrest.collect.presets.law_text import (
    SOURCE,
    LawTextClient,
    collect_law_text,
)

TEST_OC = "law-oc-1234567890"
MASK = "****"
COLUMNS = [
    "법령ID",
    "법령키",
    "법령명",
    "법종구분",
    "소관부처",
    "공포일자",
    "공포번호",
    "시행일자",
    "순서",
    "구분",
    "조문번호",
    "조문가지번호",
    "항번호",
    "항가지번호",
    "호번호",
    "호가지번호",
    "목번호",
    "목가지번호",
    "조문제목",
    "조문시행일자",
    "내용",
    "조문참고자료",
    "출처",
]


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


def _article(with_child: bool = True) -> dict[str, Any]:
    unit: dict[str, Any] = {
        "조문번호": "2",
        "조문가지번호": "3",
        "조문여부": "조문",
        "조문제목": "정의",
        "조문시행일자": "20240701",
        "조문내용": "제2조의3(정의)",
    }
    if with_child:
        unit["항"] = [
            {
                "항번호": "①",
                "항내용": "① 뜻은 다음과 같다.",
                "호": [
                    {
                        "호번호": "1.",
                        "호내용": "1. 보기",
                        "목": [{"목번호": "가.", "목내용": "가. 첫째"}],
                    }
                ],
            }
        ]
    return unit


def _preamble() -> dict[str, Any]:
    return {
        "부칙공포일자": "20240105",
        "부칙공포번호": "12345",
        "부칙내용": [["부칙 <제12345호>", "이 법은 공포한 날부터 시행한다."]],
    }


def _sample() -> dict[str, Any]:
    return {
        "법령": {
            "법령키": "0012342024010512345",
            "기본정보": {
                "법령ID": "001234",
                "법령명_한글": "가나다법",
                "공포일자": "20240105",
                "공포번호": "12345",
                "시행일자": "20240701",
                "법종구분": {"content": "법률", "법종구분코드": "A0002"},
                "소관부처": {"content": "가나다부", "소관부처코드": "1234567"},
            },
            "조문": {
                "조문단위": [
                    {
                        "조문번호": "1",
                        "조문여부": "전문",
                        "조문시행일자": "20240701",
                        "조문내용": "제1장 총칙",
                    },
                    _article(),
                ]
            },
            "부칙": {"부칙단위": [_preamble()]},
        }
    }


def _client(transport: FakeTransport) -> LawTextClient:
    return LawTextClient(TEST_OC, transport=transport, limiter=RateLimiter(0.0))


def test_request_url_has_the_documented_shape() -> None:
    transport = FakeTransport([_json(_sample())])
    _client(transport).text("001234")
    url = transport.urls[0]
    assert url.startswith("https://www.law.go.kr/DRF/lawService.do?")
    query = _query(url)
    assert query["OC"] == [TEST_OC]
    assert query["target"] == ["eflaw"]
    assert query["ID"] == ["001234"]
    assert query["type"] == ["JSON"]


def test_rows_follow_the_law_and_carry_their_numbers() -> None:
    rows = _client(FakeTransport([_json(_sample())])).text("001234")
    assert list(rows[0]) == COLUMNS
    assert [row["구분"] for row in rows] == ["제목", "조", "항", "호", "목", "부칙"]
    assert [row["순서"] for row in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[0]["내용"] == "제1장 총칙"
    article, hang, ho, mok, pre = rows[1:6]
    assert (article["조문번호"], article["조문가지번호"]) == ("2", "3")
    assert article["조문제목"] == "정의"
    assert (hang["항번호"], ho["호번호"], mok["목번호"]) == ("①", "1.", "가.")
    assert (ho["항번호"], ho["호번호"]) == ("①", "1.")
    assert (mok["조문번호"], mok["항번호"], mok["호번호"]) == ("2", "①", "1.")
    assert all(row["출처"] == SOURCE for row in rows)
    assert pre["내용"] == "부칙 <제12345호>\n이 법은 공포한 날부터 시행한다."
    assert pre["공포일자"] == "20240105"
    assert (pre["부칙공포일자"], pre["부칙공포번호"]) == ("20240105", "12345")


def test_branch_numbers_and_amendment_notes_are_kept() -> None:
    payload = _sample()
    article = payload["법령"]["조문"]["조문단위"][1]
    article["조문참고자료"] = "[전문개정 2024.1.5]"
    items = article["항"][0]["호"]
    items.append({"호번호": "1.", "호가지번호": "2", "호내용": "1의2. 다른 보기"})
    items[1]["목"] = [{"목번호": "가.", "목가지번호": "4", "목내용": [["가의4. 둘째"]]}]
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    numbers = [(row["구분"], row["호번호"], row["호가지번호"]) for row in rows[1:7]]
    assert numbers == [
        ("조", "", ""),
        ("항", "", ""),
        ("호", "1.", ""),
        ("목", "1.", ""),
        ("호", "1.", "2"),
        ("목", "1.", "2"),
    ]
    assert (rows[6]["목가지번호"], rows[6]["내용"]) == ("4", "가의4. 둘째")
    notes = [row["조문참고자료"] for row in rows]
    assert notes == ["", "[전문개정 2024.1.5]", "", "", "", "", "", ""]


def test_single_objects_and_missing_sections_are_accepted() -> None:
    payload = _sample()
    article = payload["법령"]["조문"]["조문단위"][1]
    article["항"] = article["항"][0]
    article["항"]["호"] = article["항"]["호"][0]
    article["항"]["호"]["목"] = article["항"]["호"]["목"][0]
    payload["법령"]["조문"]["조문단위"] = article
    payload["법령"]["부칙"]["부칙단위"] = _preamble()
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    assert [row["구분"] for row in rows] == ["조", "항", "호", "목", "부칙"]
    empty = {"법령": {"기본정보": payload["법령"]["기본정보"]}}
    assert _client(FakeTransport([_json(empty)])).text("001234") == []


def test_item_without_number_or_text_still_passes_children_up() -> None:
    payload = _sample()
    article = payload["법령"]["조문"]["조문단위"][1]
    article["항"] = [{"호": [{"호번호": "1.", "호내용": "1. 보기"}]}]
    payload["법령"]["부칙"] = {}
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    assert [row["구분"] for row in rows] == ["제목", "조", "호"]
    assert rows[2]["항번호"] == ""
    assert rows[2]["호번호"] == "1."


def test_texts_and_content_values_are_joined_or_unwrapped() -> None:
    payload = _sample()
    info = payload["법령"]["기본정보"]
    info["법종구분"] = "법률"
    info["소관부처"] = "가나다부"
    article = payload["법령"]["조문"]["조문단위"][1]
    article["조문내용"] = ["첫째", ["둘째", "셋째"]]
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    assert rows[0]["법종구분"] == "법률"
    assert rows[0]["소관부처"] == "가나다부"
    assert rows[1]["내용"] == "첫째\n둘째\n셋째"


def test_law_without_articles_keeps_its_whole_text() -> None:
    payload = _sample()
    payload["법령"]["조문"] = {
        "조문단위": [{"조문번호": "0", "조문여부": "전문", "조문내용": "제1조 이 법은 본문이다."}]
    }
    payload["법령"]["부칙"] = {}
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    assert len(rows) == 1
    assert rows[0]["구분"] == "제목"
    assert rows[0]["조문번호"] == "0"
    assert rows[0]["내용"] == "제1조 이 법은 본문이다."


def test_unknown_id_without_a_law_is_invalid_response() -> None:
    client = _client(FakeTransport([_json({"결과": {"값": 1}})]))
    with pytest.raises(ApiError) as info:
        client.text("001234")
    assert info.value.code == "invalid-response"


def test_access_denied_envelope_is_access_denied() -> None:
    body = _json({"result": "검증 실패", "msg": "등록되지 않은 OC입니다."})
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([body])).text("001234")
    assert info.value.code == "access-denied"


def test_http_error_and_non_json_bodies_are_api_errors() -> None:
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([(500, b"<html>error</html>")])).text("001234")
    assert info.value.code == "500"
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([(200, b"not-json")])).text("001234")
    assert info.value.code == "invalid-response"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["법령"]["조문"]["조문단위"][1].__setitem__("조문내용", {"a": "b"}),
        lambda p: p["법령"]["조문"]["조문단위"][1].__setitem__("항", "문자열"),
        lambda p: p["법령"]["조문"]["조문단위"][1]["항"][0].__setitem__("호", ["문자열"]),
        lambda p: p["법령"]["조문"].__setitem__("조문단위", "문자열"),
        lambda p: p["법령"].__setitem__("조문", {"다른이름": [{"조문내용": "글"}]}),
        lambda p: p["법령"]["조문"]["조문단위"][1]["항"][0]["호"][0].__setitem__("호", [{}]),
        lambda p: p["법령"]["조문"]["조문단위"][1]["항"][0]["호"][0]["목"][0].__setitem__(
            "목", [{}]
        ),
    ],
)
def test_unknown_shapes_raise_invalid_response(mutate: Any) -> None:
    payload = _sample()
    mutate(payload)
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([_json(payload)])).text("001234")
    assert info.value.code == "invalid-response"


def test_wrong_id_is_refused_before_any_request() -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        _client(transport).text("12345")
    with pytest.raises(ValueError):
        collect_law_text(Path("."), ["1234567"], oc=TEST_OC, transport=transport)
    with pytest.raises(ValueError):
        collect_law_text(Path("."), [], oc=TEST_OC, transport=transport)
    assert transport.urls == []


def test_collect_writes_bom_csv_for_each_law(tmp_path: Path) -> None:
    transport = FakeTransport([_json(_sample()), _json(_sample())])
    path = collect_law_text(
        tmp_path, ["001234", "001235"], oc=TEST_OC, transport=transport, limiter=RateLimiter(0.0)
    )
    assert path.name == "law_text.csv"
    text = path.read_text(encoding="utf-8-sig")
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "가나다법" in text and SOURCE in text


def test_the_oc_is_masked_in_rows_and_errors() -> None:
    payload = _sample()
    payload["법령"]["조문"]["조문단위"][1]["조문내용"] = f"제2조 {TEST_OC}"
    rows = _client(FakeTransport([_json(payload)])).text("001234")
    assert TEST_OC not in json.dumps(rows, ensure_ascii=False)
    assert MASK in rows[1]["내용"]
    encoded = urllib.parse.quote(TEST_OC, safe="")
    body = _json({"result": "실패", "msg": f"OC {TEST_OC} 또는 {encoded}"})
    with pytest.raises(ApiError) as info:
        _client(FakeTransport([body])).text("001234")
    assert TEST_OC not in info.value.message
    assert repr(_client(FakeTransport([]))) == f"LawTextClient(oc={MASK})"
