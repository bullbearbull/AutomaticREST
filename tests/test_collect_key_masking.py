"""키를 쓰는 프리셋이 오류 글, 받은 행, 결과 파일에서 키를 가리는지 보는 테스트.

서버가 요청에 실린 키를 응답에 되돌려주는 경우를 가짜 전송으로 흉내 낸다. 네트워크와 실제
키는 쓰지 않는다.
"""

from __future__ import annotations

import http.client
import io
import json
import traceback
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pytest

from automaticrest.collect.client import (
    MASK,
    ApiConnectionError,
    ApiError,
    RateLimiter,
)
from automaticrest.collect.presets import (
    data_go_kr,
    ecos,
    edinet,
    finlife,
    fred,
    kosis,
    krx,
    law_go_kr,
    opendart,
)
from automaticrest.collect.presets.apt_trade import apt_trades, collect_apt_trades
from automaticrest.collect.presets.ecos import EcosClient, collect_ecos
from automaticrest.collect.presets.edinet import EdinetClient, collect_edinet
from automaticrest.collect.presets.finlife import FinlifeClient, collect_finlife
from automaticrest.collect.presets.fred import FredClient, collect_fred, collect_fred_search
from automaticrest.collect.presets.kma_forecast import collect_village_forecast, village_forecast
from automaticrest.collect.presets.kosis import KosisClient, KosisQuery, collect_kosis
from automaticrest.collect.presets.krx import KrxClient, collect_krx
from automaticrest.collect.presets.law_go_kr import LawClient, collect_law
from automaticrest.collect.presets.opendart import OpenDartClient, collect_opendart
from automaticrest.collect.presets.worldbank import collect_worldbank

#: 가짜 키의 알맹이 — 어떤 형태로 되돌아와도 이 글자가 남으면 가리지 못한 것이다.
KEY_HEAD = "fakekey0fakekey1"
KEY_TAIL = "fakekey2fakekey3"
#: 영문 소문자·숫자 32자 — FRED와 KRX가 받는 모양.
PLAIN_KEY = KEY_HEAD + KEY_TAIL
#: 주소에 실을 때 인코딩되는 기호가 든 키.
SYMBOL_KEY = f"{KEY_HEAD}+/{KEY_TAIL}=="
#: 키와 상관없는 칸 — 가린 뒤에도 그대로여야 한다.
NAME = "가나다 1,234"
NUMBER = 1234

Response = tuple[int, bytes]


class EchoTransport:
    """요청 주소의 끝 경로에 맞춰 준비한 응답을 몇 번이든 돌려준다(KRX의 헤더 인자도 받는다)."""

    def __init__(self, respond: Callable[[str], Response]) -> None:
        self._respond = respond
        self.urls: list[str] = []

    def __call__(
        self, url: str, timeout: float, headers: Mapping[str, str] | None = None
    ) -> Response:
        self.urls.append(url)
        return self._respond(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])


@dataclass(frozen=True)
class Preset:
    """프리셋 하나를 부르는 법과, 키가 든 글을 싣는 오류·데이터 응답을 만드는 법."""

    key: str
    service: str
    error_code: str
    error: Callable[[str], bytes]
    data: Callable[[str, str], bytes]
    fetch: Callable[[EchoTransport], list[dict[str, Any]]]
    save: Callable[[EchoTransport, Path], object]


def _limiter() -> RateLimiter:
    return RateLimiter(0.0)


def _json(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _json_row(text: str) -> dict[str, Any]:
    """키가 든 글을 칸, 겹친 칸, 칸 이름에 싣고, 키와 상관없는 칸도 함께 둔 행."""
    return {
        "name": NAME,
        "number": NUMBER,
        "empty": None,
        "link": text,
        "nested": {"links": [text, NUMBER], text: NAME},
        text: NAME,
    }


def _xml_row(text: str) -> str:
    return f"<item><name>{NAME}</name><link>{escape(text)}</link></item>"


def _portal_xml(items: str) -> bytes:
    return (
        "<response><header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>"
        f"<body><items>{items}</items><pageNo>1</pageNo><totalCount>1</totalCount></body>"
        "</response>"
    ).encode()


def _portal_error(text: str) -> bytes:
    return (
        "<OpenAPI_ServiceResponse><cmmMsgHeader>"
        f"<returnAuthMsg>{escape(text)}</returnAuthMsg>"
        "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    ).encode()


def _portal_json(text: str) -> bytes:
    body = {"items": {"item": [_json_row(text)]}, "pageNo": 1, "totalCount": 1}
    header = {"resultCode": "00", "resultMsg": "OK"}
    return _json({"response": {"header": header, "body": body}})


def _opendart_data(endpoint: str, text: str) -> bytes:
    if endpoint == "company.json":
        return _json({"status": "000", "message": "정상", **_json_row(text)})
    rows = [_json_row(text)]
    return _json({"status": "000", "message": "정상", "page_no": 1, "total_page": 1, "list": rows})


def _opendart_rows(transport: EchoTransport) -> list[dict[str, Any]]:
    client = OpenDartClient(SYMBOL_KEY, transport=transport, limiter=_limiter())
    return [
        client.company("00000001"),
        *client.disclosures(corp_code="00000001"),
        *client.financial_statements("00000001", "2025", "11011"),
    ]


#: 값이 있는 서류 하나를 가리키는 칸.
EDINET_DOCUMENT = {"docID": "S1000001", "csvFlag": "1"}


def _edinet_data(endpoint: str, text: str) -> bytes:
    if endpoint == "documents.json":
        row = {**_json_row(text), **EDINET_DOCUMENT}
        return _json({"metadata": {"status": "200", "message": "OK"}, "results": [row]})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        lines = f'"要素ID"\t"項目名"\t"値"\r\n"a:Link"\t"{NAME}"\t"{text}"\r\n'
        archive.writestr("XBRL_TO_CSV/a.csv", lines.encode("utf-16-le"))
    return stream.getvalue()


def _edinet_rows(transport: EchoTransport) -> list[dict[str, Any]]:
    client = EdinetClient(SYMBOL_KEY, transport=transport, limiter=_limiter())
    rows = client.documents("2024-06-25")
    added = {"date", *EDINET_DOCUMENT}
    return [{name: row[name] for name in row if name not in added} for row in rows]


def _finlife_rows(transport: EchoTransport) -> list[dict[str, Any]]:
    client = FinlifeClient(SYMBOL_KEY, transport=transport, limiter=_limiter())
    rows = client.search("depositProductsSearch", "020000")
    return [*rows.base, *rows.options]


def _finlife_data(_endpoint: str, text: str) -> bytes:
    rows = [_json_row(text)]
    result = {"err_cd": "000", "max_page_no": 1, "now_page_no": 1}
    return _json({"result": {**result, "baseList": rows, "optionList": rows}})


def _fred_rows(transport: EchoTransport) -> list[dict[str, Any]]:
    client = FredClient(PLAIN_KEY, transport=transport, limiter=_limiter())
    return [*client.observations("GDP"), *client.search("gdp")]


def _fred_save(transport: EchoTransport, out: Path) -> None:
    collect_fred(out, "GDP", auth_key=PLAIN_KEY, transport=transport, limiter=_limiter())
    collect_fred_search(out, "gdp", auth_key=PLAIN_KEY, transport=transport, limiter=_limiter())


KOSIS_QUERY = KosisQuery("101", "DT_1", "T1", "00", "Y", start="2024", end="2025")

PRESETS: dict[str, Preset] = {
    "opendart": Preset(
        key=SYMBOL_KEY,
        service=opendart.SERVICE,
        error_code="010",
        error=lambda text: _json({"status": "010", "message": text}),
        data=_opendart_data,
        fetch=_opendart_rows,
        save=lambda transport, out: collect_opendart(
            out,
            corp_code="00000001",
            bgn_de="20250101",
            end_de="20251231",
            bsns_year="2025",
            api_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "apt_trade": Preset(
        key=SYMBOL_KEY,
        service=data_go_kr.SERVICE,
        error_code="30",
        error=_portal_error,
        data=lambda _endpoint, text: _portal_xml(_xml_row(text)),
        fetch=lambda transport: apt_trades(
            "11110", "202511", api_key=SYMBOL_KEY, transport=transport, limiter=_limiter()
        ),
        save=lambda transport, out: collect_apt_trades(
            out,
            lawd_cd="11110",
            deal_ymds="202511",
            api_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "kma_forecast": Preset(
        key=SYMBOL_KEY,
        service=data_go_kr.SERVICE,
        error_code="30",
        error=_portal_error,
        data=lambda _endpoint, text: _portal_json(text),
        fetch=lambda transport: village_forecast(
            "20261203",
            "0500",
            55,
            127,
            api_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
        save=lambda transport, out: collect_village_forecast(
            out,
            base_date="20261203",
            base_time="0500",
            nx=55,
            ny=127,
            api_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "ecos": Preset(
        key=SYMBOL_KEY,
        service=ecos.SERVICE,
        error_code="INFO-100",
        error=lambda text: _json({"RESULT": {"CODE": "INFO-100", "MESSAGE": text}}),
        data=lambda _endpoint, text: _json(
            {"StatisticSearch": {"list_total_count": 1, "row": [_json_row(text)]}}
        ),
        fetch=lambda transport: EcosClient(
            SYMBOL_KEY, transport=transport, limiter=_limiter()
        ).statistic_search("200Y101", "A", "2024", "2025"),
        save=lambda transport, out: collect_ecos(
            out,
            stat_code="200Y101",
            cycle="A",
            start="2024",
            end="2025",
            api_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "edinet": Preset(
        key=SYMBOL_KEY,
        service=edinet.SERVICE,
        error_code="401",
        error=lambda text: _json({"StatusCode": 401, "message": text}),
        data=_edinet_data,
        fetch=_edinet_rows,
        save=lambda transport, out: collect_edinet(
            out, "2024-06-25", api_key=SYMBOL_KEY, transport=transport, limiter=_limiter()
        ),
    ),
    "finlife": Preset(
        key=SYMBOL_KEY,
        service=finlife.SERVICE,
        error_code="010",
        error=lambda text: _json({"result": {"err_cd": "010", "err_msg": text}}),
        data=_finlife_data,
        fetch=_finlife_rows,
        save=lambda transport, out: collect_finlife(
            out,
            "depositProductsSearch",
            "020000",
            auth_key=SYMBOL_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "fred": Preset(
        key=PLAIN_KEY,
        service=fred.SERVICE,
        error_code="400",
        error=lambda text: _json({"error_code": 400, "error_message": text}),
        data=lambda _endpoint, text: _json(
            {
                "count": 1,
                "offset": 0,
                "observations": [_json_row(text)],
                "seriess": [_json_row(text)],
            }
        ),
        fetch=_fred_rows,
        save=_fred_save,
    ),
    "kosis": Preset(
        key=SYMBOL_KEY,
        service=kosis.SERVICE,
        error_code="11",
        error=lambda text: _json({"err": "11", "errMsg": text}),
        data=lambda _endpoint, text: _json([_json_row(text)]),
        fetch=lambda transport: KosisClient(
            SYMBOL_KEY, transport=transport, limiter=_limiter()
        ).search("인구"),
        save=lambda transport, out: collect_kosis(
            out, KOSIS_QUERY, api_key=SYMBOL_KEY, transport=transport, limiter=_limiter()
        ),
    ),
    "krx": Preset(
        key=PLAIN_KEY,
        service=krx.SERVICE,
        error_code="401",
        error=lambda text: _json({"respCode": "401", "respMsg": text}),
        data=lambda _endpoint, text: _json({"OutBlock_1": [_json_row(text)]}),
        fetch=lambda transport: KrxClient(PLAIN_KEY, transport=transport, limiter=_limiter()).daily(
            "sto/stk_bydd_trd", "20261201"
        ),
        save=lambda transport, out: collect_krx(
            out,
            "sto/stk_bydd_trd",
            "20261201",
            auth_key=PLAIN_KEY,
            transport=transport,
            limiter=_limiter(),
        ),
    ),
    "law_go_kr": Preset(
        key=SYMBOL_KEY,
        service=law_go_kr.SERVICE,
        error_code="access-denied",
        error=lambda text: _json({"result": "검증 실패", "msg": text}),
        data=lambda _endpoint, text: _json(
            {"LawSearch": {"totalCnt": 1, "page": 1, "law": [_json_row(text)]}}
        ),
        fetch=lambda transport: LawClient(
            SYMBOL_KEY, transport=transport, limiter=_limiter()
        ).search("law"),
        save=lambda transport, out: collect_law(
            out, "law", oc=SYMBOL_KEY, transport=transport, limiter=_limiter()
        ),
    ),
}

every_preset = pytest.mark.parametrize("preset", PRESETS.values(), ids=PRESETS.keys())


def _echo(key: str) -> str:
    """키가 원문과 여러 인코딩 형태로 섞인 글."""
    quoted = urllib.parse.quote(key, safe="")
    return f"원문 {key} 주소 k={quoted}&n=1 소문자 {quoted.lower()} 일부 {urllib.parse.quote(key)}"


def _assert_no_key(text: str) -> None:
    lowered = text.lower()
    assert KEY_HEAD not in lowered
    assert KEY_TAIL not in lowered


def _assert_error_hides_the_key(error: BaseException) -> None:
    """글, `repr()`, 속성, 출력되는 역추적 글 어디에도 키가 없는지 본다."""
    printed = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    _assert_no_key(f"{error}\n{error!r}\n{vars(error)}\n{error.args}\n{printed}")


@every_preset
@pytest.mark.parametrize("status", [200, 500])
def test_an_error_text_that_echoes_the_key_is_masked(preset: Preset, status: int) -> None:
    transport = EchoTransport(lambda _endpoint: (status, preset.error(_echo(preset.key))))
    with pytest.raises(ApiError) as caught:
        preset.fetch(transport)
    _assert_error_hides_the_key(caught.value)
    assert MASK in caught.value.message
    assert "원문" in caught.value.message
    assert caught.value.service == preset.service
    assert caught.value.status == status
    assert transport.urls


@every_preset
def test_an_error_text_without_the_key_is_unchanged(preset: Preset) -> None:
    text = "등록되지 않은 키입니다."
    with pytest.raises(ApiError) as caught:
        preset.fetch(EchoTransport(lambda _endpoint: (200, preset.error(text))))
    assert text in caught.value.message
    assert MASK not in caught.value.message
    assert caught.value.code == preset.error_code


@every_preset
def test_rows_that_echo_the_key_are_masked(preset: Preset) -> None:
    text = _echo(preset.key)
    rows = preset.fetch(EchoTransport(lambda endpoint: (200, preset.data(endpoint, text))))
    assert rows
    _assert_no_key(repr(rows))
    for row in rows:
        assert row["name"] == NAME
        assert row["link"].startswith(f"원문 {MASK} 주소 k={MASK}&n=1 소문자 {MASK}")


@every_preset
def test_rows_without_the_key_are_unchanged(preset: Preset) -> None:
    text = "https://example.com/view?id=1&k=%2B%2F"
    rows = preset.fetch(EchoTransport(lambda endpoint: (200, preset.data(endpoint, text))))
    expected = {"name": NAME, "link": text} if preset is PRESETS["apt_trade"] else _json_row(text)
    assert rows
    assert all(row == expected for row in rows)


@every_preset
def test_files_and_output_hide_a_key_that_the_data_echoes(
    preset: Preset, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _echo(preset.key)
    preset.save(EchoTransport(lambda endpoint: (200, preset.data(endpoint, text))), tmp_path)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files
    for path in files:
        written = path.read_text(encoding="utf-8-sig")
        _assert_no_key(written)
        assert MASK in written
        assert NAME.partition(" ")[0] in written
    output = capsys.readouterr()
    _assert_no_key(output.out + output.err)


@every_preset
def test_a_transport_error_with_the_url_hides_the_key(preset: Preset) -> None:
    def fail(_endpoint: str) -> Response:
        raise ApiConnectionError(f"연결하지 못했습니다: {_echo(preset.key)}")

    with pytest.raises(ApiConnectionError) as caught:
        preset.fetch(EchoTransport(fail))
    _assert_error_hides_the_key(caught.value)
    assert MASK in str(caught.value)


def _invalid_url(key: str) -> Exception:
    return http.client.InvalidURL(f"URL can't contain control characters. '/a b?k={key}'")


def _unicode_error(key: str) -> Exception:
    return UnicodeEncodeError("ascii", f"GET /가?k={key}", 5, 6, "ordinal not in range(128)")


def _chained(key: str) -> Exception:
    error = RuntimeError("전송 실패")
    error.__cause__ = OSError(f"/a?k={key}")
    return error


@every_preset
@pytest.mark.parametrize("make_error", [_invalid_url, _unicode_error, _chained])
def test_other_errors_that_show_the_key_become_a_masked_connection_error(
    preset: Preset, make_error: Callable[[str], Exception]
) -> None:
    error = make_error(urllib.parse.quote(preset.key, safe=""))

    def fail(_endpoint: str) -> Response:
        raise error

    with pytest.raises(ApiConnectionError) as caught:
        preset.fetch(EchoTransport(fail))
    _assert_error_hides_the_key(caught.value)
    assert type(error).__name__ in str(caught.value)


@every_preset
def test_other_errors_without_the_key_pass_through(preset: Preset) -> None:
    error = RuntimeError("전송 실패")

    def fail(_endpoint: str) -> Response:
        raise error

    with pytest.raises(RuntimeError) as caught:
        preset.fetch(EchoTransport(fail))
    assert caught.value is error


def _corp_codes(respond: Callable[[str], Response]) -> list[dict[str, str]]:
    transport = EchoTransport(respond)
    return OpenDartClient(SYMBOL_KEY, transport=transport, limiter=_limiter()).corp_codes()


def test_corp_codes_masks_an_error_that_echoes_the_key() -> None:
    body = f"<result><status>010</status><message>{escape(_echo(SYMBOL_KEY))}</message></result>"
    with pytest.raises(ApiError) as caught:
        _corp_codes(lambda _endpoint: (200, body.encode("utf-8")))
    _assert_error_hides_the_key(caught.value)
    assert MASK in caught.value.message
    assert caught.value.code == "010"


def test_corp_codes_masks_rows_that_echo_the_key() -> None:
    name = escape(_echo(SYMBOL_KEY))
    item = f"<list><corp_code>00000001</corp_code><corp_name>{name}</corp_name></list>"
    xml = f"<result>{item}</result>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("CORPCODE.xml", xml.encode("utf-8"))
    rows = _corp_codes(lambda _endpoint: (200, buffer.getvalue()))
    _assert_no_key(repr(rows))
    assert rows[0]["corp_code"] == "00000001"
    assert MASK in rows[0]["corp_name"]


def test_a_short_oc_is_masked_in_links_and_leaves_other_words_alone() -> None:
    row = {
        "법령명한글": "가나다법",
        "법령상세링크": "/DRF/lawService.do?OC=law&target=prec&MST=1",
        "다른링크": "/go?url=%2FDRF%2FlawService.do%3FOC%3Dlaw%26MST%3D1",
    }
    body = _json({"LawSearch": {"totalCnt": 1, "page": 1, "law": [row]}})
    transport = EchoTransport(lambda _endpoint: (200, body))
    rows = LawClient("law", transport=transport, limiter=_limiter()).search("law")
    assert rows == [
        {
            "법령명한글": "가나다법",
            "법령상세링크": "/DRF/lawService.do?OC=****&target=prec&MST=1",
            "다른링크": "/go?url=%2FDRF%2FlawService.do%3FOC%3D****%26MST%3D1",
        }
    ]


def test_worldbank_does_not_send_any_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (data_go_kr, ecos, finlife, fred, kosis, krx, law_go_kr, opendart):
        monkeypatch.setenv(module.KEY_ENV_VAR, PLAIN_KEY)
    row = {"indicator": {"id": "SP.POP.TOTL"}, "country": {"id": "KR"}, "date": "2024", "value": 1}
    transport = EchoTransport(lambda _endpoint: (200, _json([{"page": 1, "pages": 1}, [row]])))
    path = collect_worldbank(
        tmp_path, "SP.POP.TOTL", "KOR", transport=transport, limiter=_limiter()
    )
    assert transport.urls
    _assert_no_key("\n".join(transport.urls))
    _assert_no_key(path.read_text(encoding="utf-8-sig"))
