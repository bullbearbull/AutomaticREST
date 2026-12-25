"""판례 본문 수집을 가짜 전송으로 확인한다."""

from __future__ import annotations

import csv
import json
import urllib.parse
from pathlib import Path

import pytest

from automaticrest.collect.client import ApiConnectionError, ApiError, RateLimiter
from automaticrest.collect.presets.prec_text import PrecTextClient, collect_prec_texts

OC = "fake-prec-oc-12345"
FIELDS = (
    "판례정보일련번호",
    "사건명",
    "사건번호",
    "선고일자",
    "선고",
    "법원명",
    "법원종류코드",
    "사건종류명",
    "사건종류코드",
    "판결유형",
    "판시사항",
    "판결요지",
    "참조조문",
    "참조판례",
    "판례내용",
)


class FakeTransport:
    """응답을 돌려주고 받은 주소를 기록한다."""

    def __init__(self, body: object, *, status: int = 200) -> None:
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.urls: list[str] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        return self.status, self.body


def _client(transport: FakeTransport) -> PrecTextClient:
    return PrecTextClient(OC, transport=transport, limiter=RateLimiter(0))


def test_full_text_and_unknown_fields_without_outer_key_assumption() -> None:
    original = {
        "판례정보일련번호": 123456,
        "사건명": "가상사건",
        "판례내용": "  첫 줄\n둘째 줄  ",
        "참조조문": "가상법 제1조",
        "참조판례": "가상 판례 1",
        "선고": None,
        "추가필드": {"값": "원문"},
    }
    transport = FakeTransport({"임의의외부키": {"본문": original}})
    row = _client(transport).text("123456")
    assert all(field in row for field in FIELDS)
    assert row["판례내용"] == original["판례내용"]
    assert row["참조조문"] == original["참조조문"]
    assert row["참조판례"] == original["참조판례"]
    assert row["판례정보일련번호"] == 123456
    assert row["선고"] == row["법원명"] == ""
    assert row["추가필드"] == original["추가필드"]
    assert row["출처"] == "법제처 국가법령정보센터"
    assert row["본문상태"] == "있음"
    url = urllib.parse.urlsplit(transport.urls[0])
    assert (url.scheme, url.netloc, url.path) == ("https", "www.law.go.kr", "/DRF/lawService.do")
    assert urllib.parse.parse_qs(url.query) == {
        "OC": [OC],
        "target": ["prec"],
        "ID": ["123456"],
        "type": ["JSON"],
    }


@pytest.mark.parametrize("content", [None, "", " \n "])
def test_known_decision_without_text_is_not_error(content: str | None) -> None:
    row = _client(
        FakeTransport({"PrecService": {"사건명": "가상세금사건", "판례내용": content}})
    ).text("1")
    assert row["본문상태"] == "없음"
    assert row["판례내용"] == (content if content is not None else "")


def test_a_notice_instead_of_a_decision_is_a_row_without_text() -> None:
    notice = {"Law": "일치하는 판례가 없습니다.  판례명을 확인하여 주십시오."}
    row = _client(FakeTransport(notice)).text("615819")
    assert row["판례정보일련번호"] == "615819"
    assert row["본문상태"] == "없음" and row["판례내용"] == row["사건명"] == ""
    assert set(FIELDS) < set(row)


def test_known_decision_missing_body_field() -> None:
    row = _client(FakeTransport({"판례정보일련번호": "1"})).text("1")
    assert row["본문상태"] == "없음" and row["판례내용"] == ""


@pytest.mark.parametrize(
    "body,status",
    [
        (b"<html>test</html>", 200),
        ({"응답": {"unknown": True}}, 200),
        ({"Law": "다른 안내"}, 200),
        ({"result": "서비스원문", "msg": OC}, 200),
        ({"result": "서비스원문", "msg": OC}, 403),
    ],
)
def test_errors_are_not_empty_rows(body: object, status: int) -> None:
    with pytest.raises(ApiError) as error:
        _client(FakeTransport(body, status=status)).text("123456")
    assert error.value.status == status
    assert OC not in str(error.value) and "서비스원문" not in str(error.value)


def test_rows_and_transport_errors_mask_key() -> None:
    client = _client(
        FakeTransport({"사건명": "가상사건", "판례내용": f"앞 {OC} 뒤", "추가필드": [OC]})
    )
    row = client.text("123456")
    assert row["판례내용"] == "앞 **** 뒤"
    assert row["추가필드"] == ["****"]
    assert OC not in repr(client)

    def broken(url: str, timeout: float) -> tuple[int, bytes]:
        raise ApiConnectionError(f"가짜 전송 오류: {url}")

    with pytest.raises(ApiConnectionError) as error:
        PrecTextClient(OC, transport=broken, limiter=RateLimiter(0)).text("123456")
    assert OC not in str(error.value) and "****" in str(error.value)


def test_collect_deduplicates_and_preserves_reference_columns(tmp_path: Path) -> None:
    transport = FakeTransport(
        {"판례정보일련번호": "1", "참조조문": "법 제1조", "참조판례": "사건 1"}
    )
    path = collect_prec_texts(
        tmp_path, ["1", "1", "2"], oc=OC, transport=transport, limiter=RateLimiter(0)
    )
    assert path == tmp_path / "prec_texts.csv"
    assert [
        urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ID"][0] for url in transport.urls
    ] == ["1", "2"]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2
    assert rows[0]["참조조문"] == "법 제1조" and rows[0]["참조판례"] == "사건 1"
    assert rows[1]["본문상태"] == "없음"


@pytest.mark.parametrize("ids", [[], ["1", "bad"], ["0"], ["-1"], ["\uff11"]])
def test_invalid_ids_fail_before_any_request(tmp_path: Path, ids: list[str]) -> None:
    transport = FakeTransport({"사건명": "가상사건"})
    with pytest.raises(ValueError):
        collect_prec_texts(tmp_path, ids, oc=OC, transport=transport)
    assert transport.urls == []
    assert not (tmp_path / "prec_texts.csv").exists()


def test_direct_invalid_id_fails_before_request() -> None:
    transport = FakeTransport({"사건명": "가상사건"})
    with pytest.raises(ValueError):
        _client(transport).text("1 2")
    assert transport.urls == []


def test_numeric_id_from_list_and_string_id_are_fetched_once(tmp_path: Path) -> None:
    transport = FakeTransport({"판례정보일련번호": 123456})
    collect_prec_texts(
        tmp_path, [123456, "123456"], oc=OC, transport=transport, limiter=RateLimiter(0)
    )
    assert len(transport.urls) == 1
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(transport.urls[0]).query)["ID"] == ["123456"]


def test_boolean_id_is_not_a_number() -> None:
    transport = FakeTransport({"판례정보일련번호": 123456})
    with pytest.raises(ValueError):
        _client(transport).text(True)
    assert transport.urls == []
