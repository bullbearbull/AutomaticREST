"""공시 원본(XBRL) 받기 — 목록에서 찾은 공시의 원본을 폴더에 두고, 공시마다 한 행을 돌려준다.

원본이 이미 폴더에 있는 공시는 다시 받지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from automaticrest.collect.client import ApiError, ApiResponseTooLargeError
from automaticrest.collect.presets import opendart, sec
from automaticrest.filings import Filing, FilingStore, pack
from automaticrest.settings import data_dir

#: 원본이 폴더에 있다.
SAVED = "saved"
#: 서비스에 원본 파일이 아직 없다. 원래 XBRL을 내지 않는 공시일 수도 있다.
NO_FILE = "no_file"
#: 받은 파일이 올바르지 않아 폴더에 두지 않았다.
BROKEN = "broken"

#: 그 공시의 파일이 잘못됐다는 오류 코드. 그 밖의 오류는 다른 공시도 못 받으니 수집을 멈춘다.
_BROKEN_CODES = frozenset({opendart.INVALID_ZIP, sec.INVALID_RESPONSE})

_Rows = list[dict[str, Any]]
#: 원본 하나를 받아 (ZIP, 받은 주소)를 돌려주는 함수. 서비스에 파일이 없으면 `None`이다.
_Download = Callable[[], tuple[bytes, list[str]] | None]


def default_folder() -> Path:
    """폴더를 정하지 않았을 때 원본을 두는 곳."""
    return data_dir() / "filings"


def opendart_originals(
    client: opendart.OpenDartClient,
    store: FilingStore,
    disclosures: Iterable[Mapping[str, Any]],
    reports: Collection[str] | None = None,
) -> _Rows:
    """공시 목록에서 정기보고서를 골라 원본을 받는다. `reports`는 남길 보고서 종류다."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in disclosures:
        report = opendart.periodic_report(row.get("report_nm"))
        if report is None or (reports is not None and report.name not in reports):
            continue
        company, number, day = (
            str(row.get(name)) for name in ("corp_code", "rcept_no", "rcept_dt")
        )
        # 받는 동안 새 공시가 들어오면 앞쪽의 행이 다음 쪽에 한 번 더 온다.
        if (company, number) in found:
            continue
        filing = Filing(
            source=opendart.SERVICE,
            filing_id=number,
            company_id=company,
            company_name=str(row.get("corp_name") or ""),
            report=report.name,
            amended=report.amended,
            period_end=report.period_end.isoformat(),
            filed_at=f"{day[:4]}-{day[4:6]}-{day[6:]}",
            source_urls=(),
        )
        download = partial(_opendart_file, client, number, report.code)
        found[company, number] = _kept(store, filing, download)
    return list(found.values())


def sec_originals(
    client: sec.SecClient,
    store: FilingStore,
    cik: str,
    forms: Iterable[str],
    start: str,
    end: str,
) -> _Rows:
    """회사 하나의 공시를 찾아 원본을 받는다. 서식마다 수정 보고서(`/A`)도 함께 받는다."""
    name, filings = client.named_filings(cik, forms=forms, amendments=True, start=start, end=end)
    rows = []
    for row in filings:
        form, number = str(row.get("form")), str(row.get("accessionNumber"))
        filing = Filing(
            source=sec.SERVICE,
            filing_id=number,
            company_id=cik,
            company_name=name,
            report=form.removesuffix("/A"),
            amended=form.endswith("/A"),
            period_end=str(row.get("reportDate") or ""),
            filed_at=str(row.get("filingDate")),
            source_urls=(),
        )
        # XBRL을 내지 않은 공시는 목록에 0으로 적혀 있어, 폴더를 열어 보지 않아도 된다.
        has_file = str(row.get("isXBRL")) != "0"
        download = partial(_sec_file, client, cik, number) if has_file else _nothing
        rows.append(_kept(store, filing, download))
    return rows


def _nothing() -> None:
    """원본이 없는 공시."""


def _opendart_file(
    client: opendart.OpenDartClient, rcept_no: str, code: str
) -> tuple[bytes, list[str]] | None:
    """DART가 준 ZIP을 그대로 돌려준다."""
    data = client.xbrl_file(rcept_no, code)
    return None if data is None else (data, [opendart.xbrl_url(rcept_no, code)])


def _sec_file(client: sec.SecClient, cik: str, accession: str) -> tuple[bytes, list[str]] | None:
    """값 파일과 이름 파일을 ZIP 하나로 묶는다."""
    files = client.xbrl_files(cik, accession)
    if not files:
        return None
    return pack(files), [sec.archive_url(cik, accession, name) for name in files]


def _kept(store: FilingStore, filing: Filing, download: _Download) -> dict[str, Any]:
    """폴더에 없는 원본만 받아 두고, 공시의 행을 만든다.

    받은 파일이 잘못된 공시는 그렇다고 적고 넘어간다. 멈추면 그 공시 때문에 뒤의 공시를 모두
    받지 못한다. 한도나 연결처럼 다른 공시도 받지 못하게 하는 오류는 그대로 올린다.
    """
    status, message = SAVED, ""
    try:
        if not store.has(filing.source, filing.company_id, filing.filing_id):
            received = download()
            if received is None:
                status = NO_FILE
            else:
                data, urls = received
                store.save(replace(filing, source_urls=urls), data)
    except (ApiResponseTooLargeError, ValueError) as exc:
        status, message = BROKEN, str(exc)
    except ApiError as exc:
        if exc.code not in _BROKEN_CODES:
            raise
        status, message = BROKEN, str(exc)
    place = (filing.source, filing.company_id, filing.filing_id)
    saved = store.details(*place) if status == SAVED else {}
    return {
        "company_id": filing.company_id,
        "filing_id": filing.filing_id,
        "company_name": filing.company_name,
        "report": filing.report,
        "amended": "true" if filing.amended else "false",
        "period_end": filing.period_end,
        "filed_at": filing.filed_at,
        "status": status,
        "received_at": saved.get("received_at", ""),
        "zip_bytes": saved.get("zip_bytes", ""),
        "zip_sha256": saved.get("zip_sha256", ""),
        "file": f"{'/'.join(place)}.zip" if status == SAVED else "",
        "message": message,
    }
