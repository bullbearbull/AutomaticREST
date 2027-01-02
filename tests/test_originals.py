"""공시 원본(XBRL) 받기 테스트 — 폴더의 파일, 새것만 받기, 이어서 받을 기간, 두 연결의 출구."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import urllib.parse
import zipfile
from collections.abc import Mapping
from datetime import date
from pathlib import Path

import pytest

from automaticrest import outbound
from automaticrest.audit import AuditLog
from automaticrest.catalog import CATALOG
from automaticrest.cli import main
from automaticrest.collect.client import ApiError, ApiLimitExceeded, RateLimiter
from automaticrest.collect.presets import opendart, sec
from automaticrest.connections import CONNECTIONS, ConnectionStore
from automaticrest.filings import FilingStore
from automaticrest.load import DataStore, Loaded
from automaticrest.originals import default_folder
from automaticrest.outbound import ConnectionDisabledError, JointOutbound
from automaticrest.runner import RunResult, collect, resume, since_last
from tests import fake_apis
from tests.fake_apis import FakeApis

KEY = "abcdefghij0123456789abcdefghij01"
CONTACT = "someone@example.com"
DART = "opendart.fss.or.kr"
CORP, CIK = "00126380", "0000320193"
DAY = {"start": "2024-11-01", "end": "2024-11-01"}
SEC_DAYS = {"ciks": ["320193"], "start": "2024-08-01", "end": "2024-11-01"}


@pytest.fixture(autouse=True)
def apis(monkeypatch: pytest.MonkeyPatch) -> FakeApis:
    """대역을 끼우고, 키를 환경 변수로 주고, 쓰는 연결을 켠다."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("테스트에서 네트워크를 쓰려 했습니다.")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    fake = FakeApis()
    monkeypatch.setattr(outbound, "_OPENER", fake)
    for name in ("opendart", "sec", "sec_www"):
        env = CONNECTIONS[name].key_env
        assert env is not None
        monkeypatch.setenv(env, KEY if name == "opendart" else CONTACT)
        ConnectionStore().enable(name)
    return fake


def _zip(text: str) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("entity.xbrl", text)
    return stream.getvalue()


def _listed(*rows: tuple[str, str]) -> dict[str, object]:
    """(접수번호, 보고서명)으로 만든 공시 목록."""
    found = [
        {
            "corp_code": CORP,
            "corp_name": "가나다",
            "rcept_no": number,
            "report_nm": name,
            "rcept_dt": "20241101",
        }
        for number, name in rows
    ]
    return {"status": "000", "page_no": 1, "total_page": 1, "list": found}


def _dart(monkeypatch: pytest.MonkeyPatch, listed: object, files: Mapping[str, object]) -> None:
    """OpenDART의 대역을 바꾼다. `files`는 접수번호마다 ZIP이나 상태 코드다."""

    def answer(path: str, query: Mapping[str, str], _note: str) -> bytes:
        if path.endswith("list.json"):
            return json.dumps(listed).encode()
        found = files.get(query["rcept_no"], "014")
        if isinstance(found, bytes):
            return found
        return f"<result><status>{found}</status><message>글</message></result>".encode()

    monkeypatch.setitem(fake_apis._ROWS, DART, answer)


def _run(dataset: str, given: Mapping[str, object]) -> RunResult:
    return collect(CATALOG[dataset].plan(given), limiter=RateLimiter(0.0))


def _rows(dataset: str) -> list[dict[str, str | None]]:
    return DataStore().rows(CATALOG[dataset].dataset)


def _paths(apis: FakeApis) -> list[str]:
    """지금까지 보낸 요청의 경로. 부르고 나면 비운다."""
    found = [urllib.parse.urlsplit(request.full_url).path for request in apis.requests]
    apis.requests.clear()
    return found


def _files(folder: Path) -> list[str]:
    return sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file() and path.name != ".lock"
    )


# 보고서명


@pytest.mark.parametrize(
    ("name", "found", "code"),
    [
        ("사업보고서 (2024.12)", ("사업보고서", False, date(2024, 12, 31)), "11011"),
        ("반기보고서 (2024.06)  ", ("반기보고서", False, date(2024, 6, 30)), "11012"),
        ("분기보고서 (2024.03)", ("분기보고서", False, date(2024, 3, 31)), "11013"),
        ("분기보고서 (2024.09)", ("분기보고서", False, date(2024, 9, 30)), "11014"),
        ("[기재정정]사업보고서 (2024.02)", ("사업보고서", True, date(2024, 2, 29)), "11011"),
        ("[첨부추가]분기보고서 (2023.12)", ("분기보고서", True, date(2023, 12, 31)), "11014"),
    ],
)
def test_a_periodic_report_is_read_from_its_name(
    name: str, found: tuple[str, bool, date], code: str
) -> None:
    report = opendart.periodic_report(name)
    assert report == found
    assert report is not None
    assert report.code == code


@pytest.mark.parametrize(
    "name",
    [
        "사업보고서(유동화전문회사) (2024.12)",
        "회계법인사업보고서 (2024.06)",
        "사업보고서제출기한연장신고서 (2024.12)",
        "사업보고서 (2024.13)",
        "사업보고서",
        None,
    ],
)
def test_other_documents_are_not_periodic_reports(name: object) -> None:
    assert opendart.periodic_report(name) is None


# 폴더에 두는 파일


def test_a_korean_filing_is_kept_as_it_came(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _zip("값")
    listed = _listed(
        ("20241101000001", "[기재정정]사업보고서 (2023.12)"),
        ("20241101000002", "사업보고서(유동화전문회사) (2023.12)"),
    )
    _dart(monkeypatch, listed, {"20241101000001": data})
    assert _run("opendart_xbrl", DAY).loaded == Loaded(1, added=1)

    folder = default_folder()
    place = f"opendart/{CORP}/20241101000001"
    assert _files(folder) == [f"{place}.json", f"{place}.zip"]
    assert (folder / f"{place}.zip").read_bytes() == data
    details = json.loads((folder / f"{place}.json").read_bytes())
    received_at = details.pop("received_at")
    assert details == {
        "format": 1,
        "source": "opendart",
        "filing_id": "20241101000001",
        "company_id": CORP,
        "company_name": "가나다",
        "report": "사업보고서",
        "amended": True,
        "period_end": "2023-12-31",
        "filed_at": "2024-11-01",
        "source_urls": [
            "https://opendart.fss.or.kr/api/fnlttXbrl.xml?rcept_no=20241101000001&reprt_code=11011"
        ],
        "zip_bytes": len(data),
        "zip_sha256": hashlib.sha256(data).hexdigest(),
    }
    (row,) = _rows("opendart_xbrl")
    assert row == {
        "company_id": CORP,
        "filing_id": "20241101000001",
        "company_name": "가나다",
        "report": "사업보고서",
        "amended": "true",
        "period_end": "2023-12-31",
        "filed_at": "2024-11-01",
        "status": "saved",
        "received_at": received_at,
        "zip_bytes": str(len(data)),
        "zip_sha256": details["zip_sha256"],
        "file": f"{place}.zip",
        "message": "",
    }


def test_an_american_filing_is_packed_into_one_zip(apis: FakeApis, tmp_path: Path) -> None:
    given = {**SEC_DAYS, "folder": str(tmp_path / "원본")}
    assert _run("sec_xbrl", given).loaded == Loaded(2, added=2)
    number = "0000320193-24-000123"
    folder = f"/Archives/edgar/data/320193/{number.replace('-', '')}"
    names = ["aapl-20240928_htm.xml", "aapl-20240928_lab.xml"]
    # 목록에 XBRL이 없다고 적힌 공시는 폴더를 열어 보지 않는다.
    assert _paths(apis) == [
        f"/submissions/CIK{CIK}.json",
        f"{folder}/index.json",
        *(f"{folder}/{name}" for name in names),
    ]
    place = tmp_path / "원본" / "sec" / CIK
    assert _files(place) == [f"{number}.json", f"{number}.zip"]
    with zipfile.ZipFile(place / f"{number}.zip") as archive:
        assert archive.namelist() == names
    details = json.loads((place / f"{number}.json").read_bytes())
    assert details["source_urls"] == [f"{sec.WWW_URL}{folder}/{name}" for name in names]
    assert (details["report"], details["period_end"]) == ("10-K", "2024-09-28")
    assert [(row["report"], row["status"]) for row in _rows("sec_xbrl")] == [
        ("10-Q", "no_file"),
        ("10-K", "saved"),
    ]
    assert not default_folder().exists()


def test_amended_american_reports_come_with_the_form(monkeypatch: pytest.MonkeyPatch) -> None:
    recent = {
        "accessionNumber": [f"0000320193-24-00000{number}" for number in (1, 2, 3)],
        "filingDate": ["2024-11-01"] * 3,
        "reportDate": ["2024-09-28"] * 3,
        "form": ["10-K/A", "8-K", "10-K"],
        "isXBRL": [0, 1, 0],
    }
    body = {"name": "Example", "filings": {"recent": recent, "files": []}}
    monkeypatch.setitem(
        fake_apis._ROWS, "data.sec.gov", lambda _path, _query, _note: json.dumps(body).encode()
    )
    _run("sec_xbrl", {**SEC_DAYS, "forms": ["10-K"]})
    assert [(row["report"], row["amended"]) for row in _rows("sec_xbrl")] == [
        ("10-K", "true"),
        ("10-K", "false"),
    ]


def test_a_zip_put_there_by_hand_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, apis: FakeApis
) -> None:
    _dart(monkeypatch, _listed(("20241101000001", "사업보고서 (2023.12)")), {})
    path = default_folder() / "opendart" / CORP / "20241101000001.zip"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"mine")
    _run("opendart_xbrl", DAY)
    assert _paths(apis) == ["/api/list.json"]
    assert path.read_bytes() == b"mine"
    (row,) = _rows("opendart_xbrl")
    assert (row["status"], row["received_at"], row["zip_sha256"]) == ("saved", "", "")


def test_details_of_a_broken_description_are_empty(tmp_path: Path) -> None:
    store = FilingStore(tmp_path)
    place = tmp_path / "opendart" / CORP
    place.mkdir(parents=True)
    for text in ("", "[]", "{"):
        (place / "20241101000001.json").write_text(text, encoding="utf-8")
        assert store.details("opendart", CORP, "20241101000001") == {}


# 새것만 받기


def test_only_filings_without_a_file_are_asked_again(
    monkeypatch: pytest.MonkeyPatch, apis: FakeApis
) -> None:
    listed = _listed(
        ("20241101000001", "사업보고서 (2023.12)"), ("20241101000002", "분기보고서 (2024.09)")
    )
    files: dict[str, object] = {"20241101000001": _zip("하나")}
    _dart(monkeypatch, listed, files)
    assert _run("opendart_xbrl", DAY).loaded == Loaded(2, added=2)
    assert _paths(apis) == ["/api/list.json", "/api/fnlttXbrl.xml", "/api/fnlttXbrl.xml"]
    assert [row["status"] for row in _rows("opendart_xbrl")] == ["saved", "no_file"]

    # 원본이 늦게 올라왔다.
    files["20241101000002"] = _zip("둘")
    assert _run("opendart_xbrl", DAY).loaded == Loaded(2, changed=1, unchanged=1)
    assert _paths(apis) == ["/api/list.json", "/api/fnlttXbrl.xml"]
    assert [row["status"] for row in _rows("opendart_xbrl")] == ["saved", "saved"]

    assert _run("opendart_xbrl", DAY).loaded == Loaded(2, unchanged=2)
    assert _paths(apis) == ["/api/list.json"]


def test_a_filing_listed_twice_is_asked_once(
    monkeypatch: pytest.MonkeyPatch, apis: FakeApis
) -> None:
    row = ("20241101000001", "사업보고서 (2023.12)")
    _dart(monkeypatch, _listed(row, row), {})
    assert _run("opendart_xbrl", DAY).loaded == Loaded(1, added=1)
    assert _paths(apis) == ["/api/list.json", "/api/fnlttXbrl.xml"]


def test_a_broken_file_does_not_stop_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    names = [(f"2024110100000{number}", "사업보고서 (2023.12)") for number in (1, 2)]
    _dart(monkeypatch, _listed(*names), {names[0][0]: _zip("하나")[:-5], names[1][0]: _zip("둘")})
    _run("opendart_xbrl", DAY)
    first, second = _rows("opendart_xbrl")
    assert (first["status"], first["file"]) == ("broken", "")
    assert "온전하지 않습니다" in str(first["message"])
    assert second["status"] == "saved"


@pytest.mark.parametrize(("code", "error"), [("020", ApiLimitExceeded), ("800", ApiError)])
def test_an_error_of_the_service_stops_and_the_rest_is_resumed(
    code: str, error: type[ApiError], monkeypatch: pytest.MonkeyPatch, apis: FakeApis
) -> None:
    names = [(f"2024110100000{number}", "사업보고서 (2023.12)") for number in (1, 2)]
    files: dict[str, object] = {names[0][0]: _zip("하나"), names[1][0]: code}
    _dart(monkeypatch, _listed(*names), files)
    with pytest.raises(error):
        _run("opendart_xbrl", DAY)
    (record,) = DataStore().runs(1)
    assert record.pieces_done == 0
    _paths(apis)
    files[names[1][0]] = _zip("둘")
    assert resume(record.run_id, limiter=RateLimiter(0.0)).loaded == Loaded(2, added=2)
    # 끊기기 전에 받은 원본은 다시 받지 않는다.
    assert _paths(apis) == ["/api/list.json", "/api/fnlttXbrl.xml"]


# 조각과 조건


def test_every_day_is_a_piece_unless_companies_are_given(apis: FakeApis) -> None:
    given: dict[str, object] = {
        "start": "2024-10-31",
        "end": "2024-11-02",
        "reports": ["사업보고서"],
    }
    plan = CATALOG["opendart_xbrl"].plan(given)
    assert [piece.conditions["date"] for piece in plan.pieces] == [
        "2024-10-31",
        "2024-11-01",
        "2024-11-02",
    ]
    collect(plan, limiter=RateLimiter(0.0))
    assert [row["report"] for row in _rows("opendart_xbrl")] == ["사업보고서"]
    plan = CATALOG["opendart_xbrl"].plan({**given, "corp_codes": [CORP, CORP, "00164779"]})
    assert [piece.conditions["corp_code"] for piece in plan.pieces] == [CORP, "00164779"]


@pytest.mark.parametrize(
    ("dataset", "given"),
    [
        ("opendart_xbrl", {}),
        ("opendart_xbrl", {"start": "2024-11-01"}),
        ("opendart_xbrl", {"start": "2024-11-02", "end": "2024-11-01"}),
        ("opendart_xbrl", {"start": "2024-11-31", "end": "2024-12-01"}),
        ("opendart_xbrl", {**DAY, "reports": ["감사보고서"]}),
        ("opendart_xbrl_taxonomy", {"sj_divs": ["bs1"]}),
        ("sec_xbrl", {"ciks": ["320193"]}),
        ("sec_xbrl", {**SEC_DAYS, "ciks": ["AAPL"]}),
        ("sec_xbrl", {**SEC_DAYS, "forms": [" "]}),
    ],
)
def test_wrong_conditions_are_refused(dataset: str, given: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        CATALOG[dataset].plan(given)


def test_the_folder_is_recorded_as_a_full_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    plan = CATALOG["opendart_xbrl"].plan({**DAY, "folder": "원본"})
    assert plan.conditions["folder"] == str(tmp_path / "원본")
    assert all("folder" not in piece.conditions for piece in plan.pieces)
    assert CATALOG["opendart_xbrl"].plan(plan.conditions).conditions == plan.conditions


def test_every_statement_of_the_taxonomy_is_a_piece() -> None:
    pieces = CATALOG["opendart_xbrl_taxonomy"].plan({}).pieces
    assert [piece.conditions["sj_div"] for piece in pieces] == list(opendart.TAXONOMY_STATEMENTS)
    assert len(pieces) == 26


# 이어서 받을 기간


def test_the_first_collection_needs_a_start() -> None:
    with pytest.raises(ValueError, match="--start"):
        since_last("opendart_xbrl", {})


def test_the_next_collection_starts_a_week_before_the_last_day() -> None:
    _run("opendart_xbrl", {"start": "2024-10-31", "end": "2024-11-02"})
    # 예전 기간을 나중에 채워 넣어도 가장 나중 날에서 잇는다.
    _run("opendart_xbrl", {"start": "2024-01-01", "end": "2024-01-02"})
    today = date(2024, 11, 10)
    assert since_last("opendart_xbrl", {}, today=today) == {
        "start": "2024-10-26",
        "end": "2024-11-10",
    }
    assert since_last("opendart_xbrl", {"start": "2024-11-09", "end": None}, today=today) == {
        "start": "2024-11-09",
        "end": "2024-11-10",
    }
    assert since_last("opendart_xbrl", {"end": "2024-10-01"}) == {
        "start": "2024-10-01",
        "end": "2024-10-01",
    }


def test_a_last_day_in_the_future_is_not_taken_as_seen() -> None:
    _run("sec_xbrl", {**SEC_DAYS, "end": "2999-12-31"})
    found = since_last("sec_xbrl", {"ciks": ["320193"]})
    assert str(found["start"]) < str(found["end"]) < "2999"


def test_only_finished_runs_with_the_same_conditions_count(monkeypatch: pytest.MonkeyPatch) -> None:
    _run("sec_xbrl", {**SEC_DAYS, "ciks": ["320193", "19617"]})
    assert since_last("sec_xbrl", {"ciks": ["19617", "320193", "19617"]})["start"] == "2024-10-25"
    for other in ({"ciks": ["320193"]}, {"ciks": ["320193", "19617"], "forms": ["10-K"]}):
        with pytest.raises(ValueError, match="--start"):
            since_last("sec_xbrl", other)
    _dart(monkeypatch, {"status": "800", "message": "점검"}, {})
    with pytest.raises(ApiError):
        _run("opendart_xbrl", DAY)
    with pytest.raises(ValueError, match="--start"):
        since_last("opendart_xbrl", {})


def test_other_datasets_are_left_as_they_are() -> None:
    assert since_last("sec_filing", {"ciks": ["320193"], "start": None}) == {"ciks": ["320193"]}


# 두 연결의 출구


def test_nothing_is_sent_when_one_connection_is_off(apis: FakeApis) -> None:
    ConnectionStore().disable("sec_www")
    with pytest.raises(ConnectionDisabledError, match="connection enable sec_www"):
        _run("sec_xbrl", SEC_DAYS)
    assert apis.requests == []


def test_each_request_goes_out_through_the_connection_of_its_host(apis: FakeApis) -> None:
    _run("sec_xbrl", SEC_DAYS)
    bodies = [json.loads(record.body) for record in AuditLog().read(100)]
    sent = [body["connection"] for body in bodies if body["result"] == "sending"]
    assert sorted(sent) == ["sec", "sec_www", "sec_www", "sec_www"]
    apis.requests.clear()
    with pytest.raises(ValueError, match=r"data\.sec\.gov"):
        JointOutbound(("sec", "sec_www"))("https://example.com/")
    assert apis.requests == []


# 명령


def test_the_command_tells_where_the_files_are(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "원본"
    args = ["collect", "opendart_xbrl", "--folder", str(folder)]
    assert main(args) == 2
    assert "--start" in capsys.readouterr().err
    assert main([*args, "--start", "2024-11-01", "--end", "2024-11-01"]) == 0
    output = capsys.readouterr()
    assert "기간: 2024-11-01부터 2024-11-01까지" in output.err
    assert f"원본을 둔 공시 1건, 원본이 없는 공시 1건. 폴더: {folder}" in output.out
    assert len(_files(folder)) == 2

    assert main([*args, "--end", "2024-11-02", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["piece_count"] == 9
    assert found["folder"] == str(folder)
    assert found["originals"] == {"saved": 1, "no_file": 1, "broken": 0}


def test_a_day_without_filings_is_not_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["collect", "opendart_xbrl", "--start", "2024-11-02", "--end", "2024-11-02"]) == 0
    output = capsys.readouterr()
    assert "해당하는 공시가 없습니다" in output.out
    assert "받은 행이 없습니다" not in output.err


def test_broken_files_are_told(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = _listed(("20241101000001", "사업보고서 (2023.12)"))
    _dart(monkeypatch, listed, {"20241101000001": b"PK broken"})
    assert main(["collect", "opendart_xbrl", "--start", "2024-11-01", "--end", "2024-11-01"]) == 0
    assert "두지 않은 공시가 1건" in capsys.readouterr().err


def test_a_resumed_collection_tells_the_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files: dict[str, object] = {"20241101000001": "800"}
    _dart(monkeypatch, _listed(("20241101000001", "사업보고서 (2023.12)")), files)
    assert main(["collect", "opendart_xbrl", "--start", "2024-11-01", "--end", "2024-11-01"]) == 1
    files["20241101000001"] = _zip("하나")
    capsys.readouterr()
    assert main(["run", "resume"]) == 0
    assert f"원본을 둔 공시 1건, 원본이 없는 공시 0건. 폴더: {default_folder()}" in (
        capsys.readouterr().out
    )


def test_every_connection_of_a_dataset_is_shown(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["dataset", "describe", "sec_xbrl"]) == 0
    shown = capsys.readouterr().out
    assert "연결: sec (" in shown
    assert "연결: sec_www (" in shown
    assert main(["dataset", "list", "--connection", "sec_www"]) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == [
        "sec_ticker",
        "sec_xbrl",
    ]
