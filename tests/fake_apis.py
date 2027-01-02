"""모든 서비스의 대역 — 요청에 맞는 모양의 응답을 돌려주고, 받은 키를 되돌려준다.

네트워크와 실제 키는 쓰지 않는다. 테스트가 `automaticrest.outbound._OPENER`에 끼운다.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from email.message import Message
from typing import Any
from xml.sax.saxutils import escape

from automaticrest.collect.presets import krx, opendart_nested

Query = Mapping[str, str]


class FakeResponse(io.BytesIO):
    """`OpenerDirector`가 돌려주는 응답 대역."""

    status = 200


class FakeApis:
    """`OpenerDirector.open` 대역 — 서비스마다 정상 응답이나 오류 응답을 돌려준다.

    응답에는 요청 주소와 요청에 실린 키를 되돌려 넣는다. `failing`이 참이면 서비스마다의
    오류 응답을, `status`가 200이 아니면 HTTP 오류를 돌려준다.
    """

    def __init__(self) -> None:
        self.failing = False
        self.status = 200
        #: 연결하지 못하게 할 때 낼 오류를 만드는 함수. 주소와 키가 든 글을 받는다.
        self.error: Callable[[str], BaseException] | None = None
        self.requests: list[urllib.request.Request] = []
        self.keys: list[str] = []

    def open(self, request: urllib.request.Request, timeout: float) -> FakeResponse:
        """요청을 적어 두고 준비한 응답을 돌려준다."""
        self.requests.append(request)
        parts = urllib.parse.urlsplit(request.full_url)
        query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
        key = _sent_key(request, parts.path, query)
        self.keys.append(key)
        note = f"{request.full_url} 원문 {key} 인코딩 {urllib.parse.quote(key, safe='')}"
        if self.error is not None:
            raise self.error(note)
        reply = _ERRORS if self.failing else _ROWS
        body = reply[parts.netloc](parts.path, query, note)
        if self.status != 200:
            raise urllib.error.HTTPError(
                request.full_url, self.status, note, Message(), io.BytesIO(body)
            )
        return FakeResponse(body)


def _sent_key(request: urllib.request.Request, path: str, query: Query) -> str:
    """요청에 실린 키. 키를 보내지 않은 요청이면 빈 글자다."""
    header = request.get_header(krx.KEY_HEADER.capitalize())
    if header is not None:
        return str(header)
    if request.host in ("data.sec.gov", "www.sec.gov"):
        return str(request.get_header("User-agent")).split(" ")[1]
    if request.host == "ecos.bok.or.kr":
        return urllib.parse.unquote(path.split("/")[3])
    names = (
        "serviceKey",
        "auth",
        "api_key",
        "apiKey",
        "OC",
        "crtfc_key",
        "Subscription-Key",
        "Key",
    )
    return next((query[name] for name in names if name in query), "")


def _json(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode()


def _portal(path: str, query: Query, note: str) -> bytes:
    if path.endswith("getVilageFcst"):
        row = {
            "baseDate": query["base_date"],
            "baseTime": query["base_time"],
            "nx": int(query["nx"]),
            "ny": int(query["ny"]),
            "fcstDate": query["base_date"],
            "fcstTime": "0600",
            "fcstValue": note,
        }
        items = [{**row, "category": name} for name in ("TMP", "SKY")]
        body = {"items": {"item": items}, "pageNo": 1, "totalCount": 2}
        header = {"resultCode": "00", "resultMsg": "OK"}
        return _json({"response": {"header": header, "body": body}})
    trade = f"<item><aptNm>{escape(note)}</aptNm><dealAmount>82,500</dealAmount></item>"
    # 같은 값의 거래가 두 건이면 둘 다 진짜다.
    return (
        "<response><header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>"
        f"<body><items>{trade * 2}</items><pageNo>1</pageNo><totalCount>2</totalCount></body>"
        "</response>"
    ).encode()


def _portal_error(_path: str, _query: Query, note: str) -> bytes:
    return (
        "<OpenAPI_ServiceResponse><cmmMsgHeader>"
        f"<returnAuthMsg>{escape(note)}</returnAuthMsg>"
        "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    ).encode()


def _ecos(path: str, _query: Query, note: str) -> bytes:
    service, args = path.split("/")[2], path.split("/")[8:]
    rows: dict[str, dict[str, Any]] = {
        "StatisticSearch": {
            "STAT_CODE": args[0] if args else "",
            "ITEM_CODE1": "0101000",
            "ITEM_CODE2": None,
            "ITEM_CODE3": None,
            "ITEM_CODE4": None,
            "TIME": "202401",
            "DATA_VALUE": "3.5",
        },
        "StatisticTableList": {"STAT_CODE": "722Y001", "STAT_NAME": "기준금리", "CYCLE": "D"},
        "StatisticItemList": {"STAT_CODE": "722Y001", "ITEM_CODE": "0101000", "CYCLE": "D"},
        "KeyStatisticList": {"CLASS_NAME": "시장금리", "KEYSTAT_NAME": "기준금리"},
    }
    row = {**rows[service], "NOTE": note}
    return _json({service: {"list_total_count": 1, "row": [row]}})


def _openfiscal(path: str, query: Query, note: str) -> bytes:
    name = path.split("/")[-1]
    sent = {k: v for k, v in query.items() if k not in ("Key", "Type", "pIndex", "pSize")}
    head = [{"list_total_count": 1}, {"RESULT": {"CODE": "INFO-000", "MESSAGE": "정상"}}]
    return _json({name: [{"head": head}, {"row": [{**sent, "NOTE": note}]}]})


def _zip(name: str, content: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    return stream.getvalue()


def _edinet(path: str, query: Query, note: str) -> bytes:
    if path.endswith("/documents.json"):
        row = {"docID": "S100TR7I", "edinetCode": "E02144", "docTypeCode": "120", "csvFlag": "1"}
        rows = [{"seqNumber": number, **row, "docDescription": note} for number in (1, 2)]
        return _json({"metadata": {"status": "200", "message": "OK"}, "results": rows})
    header = "要素ID 項目名 コンテキストID 相対年度 連結・個別 期間・時点 ユニットID 単位 値"
    # 같은 항목에 똑같은 값이 두 번 나오면 둘 다 남는다.
    value = ["jppfs_cor:Assets", note, "CurrentYearInstant", "当期末", "連結", "時点", "JPY", "円"]
    lines = [header.split(" "), [*value, "100"], [*value, "100"], [*value, "90"]]
    text = "".join("\t".join(f'"{cell}"' for cell in line) + "\r\n" for line in lines)
    return _zip("XBRL_TO_CSV/jpcrp030000-asr-001.csv", text.encode("utf-16-le"))


def _edinet_dl(_path: str, _query: Query, _note: str) -> bytes:
    text = (
        "ダウンロード実行日,2026年12月25日現在,件数,2件\r\n"
        '"ＥＤＩＮＥＴコード","上場区分","提出者名","証券コード"\r\n'
        '"E02144","上場","トヨタ自動車株式会社","72030"\r\n"E00001","","見本","　"\r\n'
    )
    return _zip("EdinetcodeDlInfo.csv", text.encode("cp932"))


def _finlife(path: str, query: Query, note: str) -> bytes:
    row = {"dcls_month": "202412", "fin_co_no": "0010001", "fin_prdt_cd": "A1", "etc_note": note}
    options = [{**row, "save_trm": term} for term in ("6", "12")]
    result = {"err_cd": "000", "max_page_no": 1, "now_page_no": 1}
    return _json({"result": {**result, "baseList": [row], "optionList": options}})


def _fred(path: str, query: Query, note: str) -> bytes:
    times = {"realtime_start": "2026-12-24", "realtime_end": "2026-12-24"}
    if path.endswith("/observations"):
        rows = [{**times, "date": f"2024-0{month}-01", "value": note} for month in (1, 2)]
        return _json({"count": 2, "offset": 0, "observations": rows})
    row = {"id": "GDP", **times, "title": "Gross Domestic Product", "notes": note}
    return _json({"count": 1, "offset": 0, "seriess": [row]})


def _kosis(path: str, query: Query, note: str) -> bytes:
    table = {"ORG_ID": "101", "TBL_ID": "DT_1IN1502", "TBL_NM": "인구"}
    if path.endswith("statisticsParameterData.do"):
        if not {"startPrdDe", "newEstPrdCnt"} & set(query):
            return _json({"err": "30", "errMsg": "데이터가 존재하지 않습니다."})
        row = {**table, "PRD_SE": "Y", "ITM_ID": "T100", "C1": "00", "DT": "1", "NOTE": note}
        return _json([{**row, "PRD_DE": year} for year in ("2023", "2024")])
    if path.endswith("statisticsSearch.do"):
        return _json([{**table, "QUERY": query["searchNm"], "STAT_DB_CNT": "1", "LINK_URL": note}])
    return _json([{"VW_CD": query["vwCd"], "LIST_ID": "A_1", "LIST_NM": note}])


def _krx(path: str, query: Query, note: str) -> bytes:
    rows = [{"BAS_DD": query["basDd"], "IDX_NM": name, "NOTE": note} for name in ("KRX 100", "TMI")]
    return _json({"OutBlock_1": rows})


def _law(path: str, query: Query, note: str) -> bytes:
    if path.endswith("lawService.do"):
        return _json(_law_service(query, note))
    names = {
        "law": "법령일련번호",
        "prec": "판례일련번호",
        "admrul": "행정규칙일련번호",
        "ordin": "자치법규일련번호",
        "expc": "법령해석례일련번호",
    }
    target = query["target"]
    row = {"id": "1", names[target]: "1234", "상세링크": note}
    row_key = "law" if target == "ordin" else target
    return _json({"Search": {"totalCnt": "1", "page": "1", row_key: [row]}})


def _law_service(query: Query, note: str) -> dict[str, Any]:
    """법령 전문 조회의 짧은 대역. 조문과 부칙을 하나씩 둔다."""
    law_id = query["ID"]
    article = {
        "조문번호": "1",
        "조문여부": "조문",
        "조문제목": "목적",
        "조문시행일자": "20240701",
        "조문내용": f"제1조(목적) {note}",
        "항": [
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
        ],
    }
    return {
        "법령": {
            "법령키": f"{law_id}2024010512345",
            "기본정보": {
                "법령ID": law_id,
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
                    article,
                ]
            },
            "부칙": {
                "부칙단위": [
                    {
                        "부칙공포일자": "20240105",
                        "부칙공포번호": "12345",
                        "부칙내용": [["부칙 <제12345호>", "이 법은 공포한 날부터 시행한다."]],
                    }
                ]
            },
        }
    }


def _opendart(path: str, query: Query, note: str) -> bytes:
    endpoint = path.rsplit("/", 1)[1]
    corp = {"corp_code": query.get("corp_code", "00126380"), "corp_name": "가나다"}
    ok = {"status": "000", "message": "정상"}
    if endpoint == "corpCode.xml":
        fields = "".join(f"<{name}>{value}</{name}>" for name, value in corp.items())
        xml = f"<result><list>{fields}<corp_eng_name>{escape(note)}</corp_eng_name></list></result>"
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("CORPCODE.xml", xml)
        return stream.getvalue()
    if endpoint == "company.json":
        return _json({**ok, **corp, "hm_url": note})
    if endpoint == "list.json" and query.get("pblntf_ty") == "A":
        return _json(_periodic_reports(corp, query, note))
    if endpoint == "fnlttXbrl.xml":
        if query["rcept_no"] != "20241101000001":
            missing = f"<status>014</status><message>{escape(note)}</message>"
            return f"<result>{missing}</result>".encode()
        return _zip("entity00126380_2024-09-30.xbrl", b"<xbrl/>")
    if endpoint == "list.json":
        row = {**corp, "rcept_no": "20240101000001", "report_nm": note}
        return _json({**ok, "page_no": 1, "total_page": 1, "list": [row]})
    base = {name: query[name] for name in ("corp_code", "bsns_year", "reprt_code") if name in query}
    names = ("자산총계", "부채총계", "부채총계")
    if endpoint == "fnlttSinglAcntAll.json":
        return _json({**ok, "list": [{**base, "account_nm": name, "note": note} for name in names]})
    # 그 밖의 API는 열쇠 칸을 함께 준다. 묶음으로 오는 API는 `group`을 읽는다.
    keys = {**corp, "rcept_no": "20240101000001"}
    keys["idx_cl_code"] = query.get("idx_cl_code", "M210000")
    rows = [{**base, **keys, "account_nm": name, "note": note} for name in names]
    specs = opendart_nested.REGISTRATION_APIS.values()
    titles = sorted({group.title for spec in specs for group in spec.groups})
    return _json(
        {**ok, "list": rows, "group": [{"title": title, "list": rows} for title in titles]}
    )


def _periodic_reports(corp: dict[str, str], query: Query, note: str) -> dict[str, Any]:
    """2024년 11월 1일에 접수한 공시 셋 — 정기보고서가 아닌 서류와, 원본이 없는 정정 공시가 있다."""
    if not query["bgn_de"] <= "20241101" <= query["end_de"]:
        return {"status": "013", "message": "조회된 데이타가 없습니다."}
    names = (
        "분기보고서 (2024.09)",
        "[기재정정]사업보고서 (2023.12)",
        "회계법인사업보고서 (2024.06)",
    )
    rows = [
        {**corp, "corp_name": note, "report_nm": name, "rcept_no": f"2024110100000{number}"}
        for number, name in enumerate(names, start=1)
    ]
    found = [{**row, "rcept_dt": "20241101"} for row in rows]
    return {"status": "000", "message": "정상", "page_no": 1, "total_page": 1, "list": found}


def _sec_www(path: str, _query: Query, note: str) -> bytes:
    if path.endswith("/index.json"):
        names = ("aapl-20240928_htm.xml", "aapl-20240928_lab.xml", "aapl-20240928.xsd")
        return _json({"directory": {"item": [{"name": name} for name in names]}})
    if path.startswith("/Archives/"):
        return b"<xbrl/>"
    rows = [[320193, note, "AAPL", "Nasdaq"], [1067983, "BERKSHIRE", "BRK-A", None]]
    return _json({"fields": ["cik", "name", "ticker", "exchange"], "data": rows})


def _sec(path: str, _query: Query, note: str) -> bytes:
    if path.startswith("/submissions/"):
        filing = {
            "accessionNumber": ["0000320193-24-000123", "0000320193-24-000081"],
            "filingDate": ["2024-11-01", "2024-08-02"],
            "reportDate": ["2024-09-28", "2024-06-29"],
            "form": ["10-K", "10-Q"],
            "isXBRL": [1, 0],
            "primaryDocDescription": [note, note],
        }
        listed = {"recent": filing, "files": []}
        return _json({"cik": "0000320193", "name": note, "tickers": ["AAPL"], "filings": listed})
    value: dict[str, Any] = {"end": "2024-09-28", "val": 364980000000, "accn": "0000320193-24"}
    if "/frames/" in path:
        taxonomy, tag, unit, period = path.removesuffix(".json").split("/")[-4:]
        head = {"taxonomy": taxonomy, "tag": tag, "ccp": period, "uom": unit, "label": note}
        rows = [{**value, "cik": cik, "entityName": note} for cik in (320193, 1046179)]
        return _json({**head, "data": rows})
    concept = {"label": note, "units": {"USD": [value, {**value, "frame": "CY2024Q3I"}]}}
    if "/companyconcept/" in path:
        taxonomy, tag = path.removesuffix(".json").split("/")[-2:]
        return _json({"entityName": note, "taxonomy": taxonomy, "tag": tag, **concept})
    return _json({"entityName": note, "facts": {"us-gaap": {"Assets": concept}}})


def _twse(path: str, _query: Query, note: str) -> bytes:
    name = path.rsplit("/", 1)[1]
    row = {"出表日期": "1151225", "公司代號": "2330", "公司名稱": "台積電", "備註 ": note}
    if name == "t187ap04_L":
        return _json([{**row, "發言日期": "1151224", "發言時間": "140147"}] * 2)
    if name == "t187ap05_L":
        return _json([{**row, "資料年月": "11511"}])
    if name == "t187ap03_L":
        return _json([row])
    # 재무제표는 업종마다 다른 회사가 들어 있다.
    return _json([{**row, "公司代號": name.rsplit("_", 1)[1], "年度": "115", "季別": "3"}])


def _worldbank(path: str, query: Query, note: str) -> bytes:
    meta = {"page": 1, "pages": 1, "total": 1}
    if path.endswith("/country"):
        return _json([meta, [{"id": "KOR", "name": "Korea, Rep.", "note": note}]])
    if "/country/" not in path:
        return _json([meta, _worldbank_indicators(path)])
    row: dict[str, Any] = {
        "indicator": {"id": path.rsplit("/", 1)[1], "value": "Population, total"},
        "country": {"id": "KR", "value": "Korea, Rep."},
        "date": "2024",
        "value": 51751065,
    }
    if "mrnev" in query:
        # 값이 있는 최근 시점만 부르면 출처와 단위가 오지 않는다.
        return _json([{**meta, "sourceid": None}, [row]])
    return _json([{**meta, "sourceid": query.get("source", "2")}, [{**row, "unit": ""}]])


def _worldbank_indicators(path: str) -> list[dict[str, Any]]:
    """지표 목록. `/source/88/indicator`면 그 출처만, `/indicator/CoCA_fexp`면 그 지표만이다."""
    health = [{"id": "8", "value": "Health"}]
    rows: list[dict[str, Any]] = [
        {"id": name, "source": {"id": source, "value": "출처"}, "topics": topics}
        for name, source, topics in (
            ("SP.POP.TOTL", "2", health),
            ("CoCA_fexp", "93", []),
            ("CoCA_fexp", "88", []),
            ("CoCA_fexp", "88", health),
            ("NO.SOURCE", None, []),
        )
    ]
    parts = path.split("/")
    if "source" in parts:
        rows = [row for row in rows if row["source"]["id"] == parts[parts.index("source") + 1]]
    elif parts[-1] != "indicator":
        rows = [row for row in rows if row["id"] == parts[-1]]
    if rows and not rows[-1]["topics"]:
        # 쪽의 마지막 행에서는 빈 목록이 이렇게 온다.
        rows[-1]["topics"] = [{}]
    return rows


_ROWS: dict[str, Callable[[str, Query, str], bytes]] = {
    "apis.data.go.kr": _portal,
    "ecos.bok.or.kr": _ecos,
    "api.edinet-fsa.go.jp": _edinet,
    "disclosure2dl.edinet-fsa.go.jp": _edinet_dl,
    "finlife.fss.or.kr": _finlife,
    "api.stlouisfed.org": _fred,
    "kosis.kr": _kosis,
    "data-dbg.krx.co.kr": _krx,
    "www.law.go.kr": _law,
    "opendart.fss.or.kr": _opendart,
    "openapi.openfiscaldata.go.kr": _openfiscal,
    "data.sec.gov": _sec,
    "www.sec.gov": _sec_www,
    "openapi.twse.com.tw": _twse,
    "api.worldbank.org": _worldbank,
}

_ERRORS: dict[str, Callable[[str, Query, str], bytes]] = {
    "apis.data.go.kr": _portal_error,
    "ecos.bok.or.kr": lambda _p, _q, note: _json({"RESULT": {"CODE": "INFO-100", "MESSAGE": note}}),
    "api.edinet-fsa.go.jp": lambda _p, _q, note: _json({"StatusCode": 401, "message": note}),
    "disclosure2dl.edinet-fsa.go.jp": lambda _p, _q, note: f"<html>{escape(note)}</html>".encode(),
    "finlife.fss.or.kr": lambda _p, _q, note: _json({"result": {"err_cd": "010", "err_msg": note}}),
    "api.stlouisfed.org": lambda _p, _q, note: _json({"error_code": 400, "error_message": note}),
    "kosis.kr": lambda _p, _q, note: _json({"err": "11", "errMsg": note}),
    "data-dbg.krx.co.kr": lambda _p, _q, note: _json({"respCode": "401", "respMsg": note}),
    "www.law.go.kr": lambda _p, _q, note: _json({"result": note, "msg": note}),
    "opendart.fss.or.kr": lambda _p, _q, note: _json({"status": "010", "message": note}),
    "openapi.openfiscaldata.go.kr": lambda _p, _q, note: _json(
        {"RESULT": {"CODE": "ERROR-300", "MESSAGE": note}}
    ),
    "data.sec.gov": lambda _p, _q, note: f"<html>{escape(note)}</html>".encode(),
    "www.sec.gov": lambda _p, _q, note: f"<html>{escape(note)}</html>".encode(),
    "openapi.twse.com.tw": lambda _p, _q, note: f"<html>{escape(note)}</html>".encode(),
    "api.worldbank.org": lambda _p, _q, note: _json([{"message": [{"id": "120", "value": note}]}]),
}
