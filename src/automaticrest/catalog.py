"""모을 수 있는 데이터셋의 목록 — 데이터셋마다 조건과, 조건으로 조각을 만드는 방법."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from automaticrest.collect.client import RateLimiter, ascii_int
from automaticrest.collect.presets import (
    data_go_kr,
    ecos,
    edinet,
    finlife,
    fred,
    kosis,
    krx,
    law_go_kr,
    law_text,
    opendart,
    opendart_nested,
    openfiscal,
    sec,
    twse,
    worldbank,
)
from automaticrest.collect.presets.apt_trade import apt_trades
from automaticrest.collect.presets.kma_forecast import BASE_TIMES, village_forecast
from automaticrest.datasets import (
    WORLDBANK_DATA,
    Dataset,
    Piece,
    Plan,
    Sender,
    worldbank_data,
)
from automaticrest.filings import FilingStore
from automaticrest.originals import default_folder, opendart_originals, sec_originals

_Rows = list[dict[str, Any]]

_YEAR = r"\d{4}"
_MONTH = r"\d{6}"
_DAY = r"\d{8}"
_DASHED_DAY = r"\d{4}-\d{2}-\d{2}"

#: 조건을 확인할 때 키 대신 넘기는 글자. 프리셋이 키의 모양을 보므로 모든 서비스가 받는 모양이다.
_SAMPLE_KEY = "0" * 32
#: 키 대신 이메일을 받는 서비스에 넘기는 글자.
_SAMPLE_CONTACT = "me@example.com"


@dataclass(frozen=True)
class Condition:
    """수집 조건 하나. `many`면 값을 여러 개 받고, `number`면 정수, `folder`면 폴더를 받는다.

    `in_example`이면 꼭 필요하지는 않아도 예에 넣는다.
    """

    name: str
    text: str
    example: str | int | tuple[str, ...]
    required: bool = False
    many: bool = False
    number: bool = False
    pattern: str | None = None
    choices: tuple[str, ...] = ()
    in_example: bool = False
    folder: bool = False

    @property
    def option(self) -> str:
        """명령에서 쓰는 옵션 이름."""
        return f"--{self.name.replace('_', '-')}"

    def read(self, value: object) -> object:
        """값의 모양을 확인하고 다듬는다. 틀리면 `ValueError`이고, 글에 값을 담지 않는다."""
        if not self.many:
            return self._read_one(value)
        items = list(value) if isinstance(value, (list, tuple)) else [value]
        if not items:
            raise ValueError(f"{self.name}: 값이 없습니다.")
        return [self._read_one(item) for item in items]

    def _read_one(self, value: object) -> object:
        """값 하나를 확인한다."""
        if self.number:
            number = ascii_int(value.strip()) if isinstance(value, str) else value
            if isinstance(number, bool) or not isinstance(number, int):
                raise ValueError(f"{self.name}: 정수여야 합니다.")
            return number
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{self.name}: 비어 있지 않은 글자여야 합니다.")
        text = value.strip()
        if self.choices and text not in self.choices:
            raise ValueError(f"{self.name}: {', '.join(self.choices)} 가운데 하나여야 합니다.")
        if self.pattern is not None and not re.fullmatch(self.pattern, text, re.ASCII):
            raise ValueError(f"{self.name}: 모양이 다릅니다(예: {self.example_text}).")
        # 다른 폴더에서 이어받아도 같은 곳에 두도록 전체 경로로 적는다.
        return str(Path(text).expanduser().absolute()) if self.folder else text

    @property
    def example_text(self) -> str:
        """명령에 그대로 붙여 넣을 수 있는 예."""
        values = self.example if isinstance(self.example, tuple) else (str(self.example),)
        return " ".join(f'"{value}"' if " " in value else value for value in values)


@dataclass(frozen=True)
class Collection:
    """모을 수 있는 데이터셋 하나. `split`은 확인한 조건을 받아 수집을 조각으로 나눈다.

    `originals`가 참이면 원본 파일을 폴더에 두는 데이터셋이다. 조건에 `start`와 `end`가 있고,
    주지 않은 기간은 `runner.since_last`가 마지막으로 끝낸 수집에 이어서 채운다.
    """

    dataset: Dataset
    title: str
    conditions: tuple[Condition, ...]
    split: Callable[..., list[Piece]]
    originals: bool = False

    @property
    def example(self) -> tuple[Condition, ...]:
        """그대로 모을 수 있는 예에 넣는 조건."""
        return tuple(item for item in self.conditions if item.required or item.in_example)

    def plan(self, given: Mapping[str, object]) -> Plan:
        """조건을 모두 확인해 수집 계획을 만든다. 틀리면 요청을 보내기 전에 `ValueError`를 낸다.

        계획에는 준 조건만 이름 그대로 남으므로, 저장소의 수집 기록에 있는 조건으로 같은
        계획을 다시 만들 수 있다.
        """
        names = {condition.name for condition in self.conditions}
        if not names.issuperset(given):
            known = ", ".join(sorted(names)) or "없음"
            raise ValueError(f"{self.dataset.name}에 없는 조건이 있습니다. 조건: {known}")
        values: dict[str, object] = {}
        for condition in self.conditions:
            value = given.get(condition.name)
            if value is not None:
                values[condition.name] = condition.read(value)
            elif condition.required:
                raise ValueError(f"{self.dataset.name}에는 {condition.name} 조건이 필요합니다.")
        pieces = self.split(**values)
        for piece in pieces:
            _check(piece, self.dataset.connection)
        return Plan(self.dataset, values, pieces)


class _NotSent(Exception):
    """조건을 확인하느라 요청을 보내기 직전에 멈췄을 때."""


def _stop(url: str, timeout: float, headers: Mapping[str, str] | None = None) -> tuple[int, bytes]:
    """요청을 보내지 않는 출구."""
    raise _NotSent


def _check(piece: Piece, connection: str) -> None:
    """프리셋이 요청을 보내기 직전까지 가 보고, 조건이 틀리면 `ValueError`를 낸다."""
    key = _SAMPLE_CONTACT if connection in (sec.SERVICE, sec.WWW_SERVICE) else _SAMPLE_KEY
    with suppress(_NotSent):
        piece.fetch(_stop, RateLimiter(0.0), key)


def _unique(values: Iterable[str]) -> list[str]:
    """겹친 값은 처음 것만 남긴다."""
    return list(dict.fromkeys(values))


def _unique_ignoring_case(values: Iterable[str]) -> list[str]:
    """대소문자를 무시하고 겹친 값은 처음 것만 남긴다."""
    seen: set[str] = set()
    kept: list[str] = []
    for value in values:
        key = value.casefold()
        if key not in seen:
            seen.add(key)
            kept.append(value)
    return kept


def _with(added: Mapping[str, object], rows: _Rows) -> _Rows:
    """행마다 요청한 조건을 칸으로 더한다. 같은 이름의 칸이 있으면 요청한 값을 쓴다."""
    return [{**added, **row, **added} for row in rows]


def _filled(names: Iterable[str], rows: _Rows) -> _Rows:
    """열쇠 칸 가운데 서비스가 비워 두는 것을 빈 글자로 채운다."""
    blank = dict.fromkeys(names, "")
    return [
        {**blank, **row, **{name: "" for name in blank if row.get(name) is None}} for row in rows
    ]


def _without(names: Iterable[str], rows: _Rows) -> _Rows:
    """요청할 때마다 달라지는 칸을 뺀다."""
    dropped = set(names)
    return [{name: value for name, value in row.items() if name not in dropped} for row in rows]


# 공공데이터포털


def _apt_trade(lawd_cds: list[str], deal_ymds: list[str]) -> list[Piece]:
    """지역과 달마다 한 조각이다."""

    def piece(lawd_cd: str, deal_ymd: str) -> Piece:
        added = {"lawd_cd": lawd_cd, "deal_ymd": deal_ymd}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            rows = apt_trades(lawd_cd, deal_ymd, api_key=key, transport=send, limiter=limiter)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code, month) for code in _unique(lawd_cds) for month in _unique(deal_ymds)]


def _village_forecast(base_date: str, base_time: str, nx: int, ny: int) -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        return village_forecast(
            base_date, base_time, nx, ny, api_key=key, transport=send, limiter=limiter
        )

    conditions = {"base_date": base_date, "base_time": base_time, "nx": nx, "ny": ny}
    return [Piece(conditions, fetch)]


_DATA_GO_KR = (
    Collection(
        # 거래마다 붙는 번호가 없고 똑같은 거래가 여러 건일 수 있어, 지역과 달을 묶음으로 바꾼다.
        Dataset("apt_trade", data_go_kr.SERVICE, ("lawd_cd", "deal_ymd"), unique=False),
        "아파트 매매 실거래가",
        (
            Condition(
                "lawd_cds",
                "법정동코드 앞 5자리",
                ("11110", "11140"),
                required=True,
                many=True,
                pattern=r"\d{5}",
            ),
            Condition(
                "deal_ymds",
                "계약한 달",
                ("202411", "202412"),
                required=True,
                many=True,
                pattern=_MONTH,
            ),
        ),
        _apt_trade,
    ),
    Collection(
        Dataset(
            "kma_village_forecast",
            data_go_kr.SERVICE,
            ("baseDate", "baseTime", "nx", "ny", "fcstDate", "fcstTime", "category"),
        ),
        "기상청 단기예보",
        (
            Condition("base_date", "발표일(최근 3일)", "20261224", required=True, pattern=_DAY),
            Condition("base_time", "발표 시각", "0500", required=True, choices=BASE_TIMES),
            Condition("nx", "격자 X", 60, required=True, number=True),
            Condition("ny", "격자 Y", 127, required=True, number=True),
        ),
        _village_forecast,
    ),
)


# 한국은행 ECOS

_ECOS_TIME = r"\d{4}(?:S\d|Q\d|\d{2}(?:S\d|\d{2})?)?"
_ECOS_ITEMS = tuple(f"ITEM_CODE{level}" for level in range(1, ecos.MAX_ITEM_CODES + 1))


def _ecos_statistic(
    stat_code: str, cycle: str, start: str, end: str, item_codes: list[str] | None = None
) -> list[Piece]:
    codes = item_codes or []

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = ecos.EcosClient(key, transport=send, limiter=limiter)
        return _filled(_ECOS_ITEMS, client.statistic_search(stat_code, cycle, start, end, codes))

    conditions = {"stat_code": stat_code, "cycle": cycle, "start": start, "end": end}
    return [Piece({**conditions, "item_codes": codes}, fetch)]


def _ecos_table(stat_code: str | None = None) -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = ecos.EcosClient(key, transport=send, limiter=limiter)
        return client.statistic_table_list(stat_code)

    return [Piece({} if stat_code is None else {"stat_code": stat_code}, fetch)]


def _ecos_item(stat_codes: list[str]) -> list[Piece]:
    """통계표마다 한 조각이다."""

    def piece(stat_code: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = ecos.EcosClient(key, transport=send, limiter=limiter)
            return client.statistic_item_list(stat_code)

        return Piece({"stat_code": stat_code}, fetch)

    return [piece(code) for code in _unique(stat_codes)]


def _ecos_key_statistic() -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        return ecos.EcosClient(key, transport=send, limiter=limiter).key_statistic_list()

    return [Piece({}, fetch)]


_ECOS = (
    Collection(
        Dataset("ecos_statistic", ecos.SERVICE, ("STAT_CODE", *_ECOS_ITEMS, "TIME"), unique=False),
        "통계 값",
        (
            Condition("stat_code", "통계표코드(ecos_table에서 찾음)", "722Y001", required=True),
            Condition(
                "cycle",
                "주기(A 년, S 반년, Q 분기, M 월, SM 반월, D 일)",
                "M",
                required=True,
                choices=ecos.CYCLES,
            ),
            Condition(
                "start",
                "시작(2024, 2024S1, 2024Q1, 202401, 202401S1, 20240101)",
                "202401",
                required=True,
                pattern=_ECOS_TIME,
            ),
            Condition("end", "끝(시작과 같은 모양)", "202412", required=True, pattern=_ECOS_TIME),
            Condition("item_codes", "항목코드 1~4(ecos_item에서 찾음)", ("0101000",), many=True),
        ),
        _ecos_statistic,
    ),
    Collection(
        Dataset("ecos_table", ecos.SERVICE, ("STAT_CODE",), unique=False),
        "통계표 목록",
        (Condition("stat_code", "통계표코드 하나만 볼 때", "722Y001"),),
        _ecos_table,
    ),
    Collection(
        Dataset("ecos_item", ecos.SERVICE, ("STAT_CODE",), unique=False),
        "통계표의 항목 목록",
        (Condition("stat_codes", "통계표코드", ("722Y001",), required=True, many=True),),
        _ecos_item,
    ),
    Collection(
        Dataset("ecos_key_statistic", ecos.SERVICE, ("CLASS_NAME", "KEYSTAT_NAME"), unique=False),
        "100대 통계지표",
        (),
        _ecos_key_statistic,
    ),
)


# 일본 EDINET


def _edinet_code() -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, _key: str) -> _Rows:
        return [*edinet.code_list(transport=send, limiter=limiter)]

    return [Piece({}, fetch)]


def _edinet_document(
    start: str,
    end: str | None = None,
    edinet_codes: list[str] | None = None,
    doc_types: list[str] | None = None,
) -> list[Piece]:
    """하루마다 한 조각이다."""
    given = {"edinet_codes": edinet_codes, "doc_types": doc_types}
    chosen = {name: _unique(values) for name, values in given.items() if values is not None}

    def piece(day: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = edinet.EdinetClient(key, transport=send, limiter=limiter)
            return client.documents(day, **chosen)

        return Piece({"date": day, **chosen}, fetch)

    return [piece(day) for day in edinet.days(start, end)]


def _edinet_value(doc_ids: list[str], elements: list[str] | None = None) -> list[Piece]:
    """서류마다 한 조각이다."""
    chosen = {} if elements is None else {"elements": _unique(elements)}

    def piece(doc_id: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = edinet.EdinetClient(key, transport=send, limiter=limiter)
            return client.values(doc_id, **chosen)

        return Piece({"doc_id": doc_id, **chosen}, fetch)

    return [piece(doc_id) for doc_id in _unique(doc_ids)]


_EDINET = (
    Collection(
        Dataset("edinet_code", edinet.CODES_SERVICE, ("edinetCode",)),
        "일본 기업 목록(서류를 내는 회사와 사람의 EDINET 코드, 이름, 증권 코드)",
        (),
        _edinet_code,
    ),
    Collection(
        Dataset("edinet_document", edinet.SERVICE, ("date", "seqNumber")),
        "일본 공시 서류의 목록",
        (
            Condition(
                "start",
                "첫날(일본 시간). 10년이 지나지 않은 날만 받을 수 있음",
                "2024-06-25",
                required=True,
                pattern=_DASHED_DAY,
            ),
            Condition(
                "end",
                f"마지막 날(최대 {edinet.MAX_DAYS}일). 없으면 하루",
                "2024-06-26",
                pattern=_DASHED_DAY,
            ),
            Condition(
                "edinet_codes",
                "서류를 낸 회사의 EDINET 코드(edinet_code에서 찾음). 없으면 모든 회사",
                ("E02144",),
                many=True,
                pattern=r"[A-Z]\d{5}",
            ),
            Condition(
                "doc_types",
                "서류 종류(120 유가증권보고서, 140 분기보고서, 160 반기보고서, 180 임시보고서, "
                "350 대량보유보고서 등). 없으면 모든 종류",
                ("120", "160"),
                many=True,
                pattern=r"\d{3}",
            ),
        ),
        _edinet_document,
    ),
    Collection(
        # 한 항목에 값이 여럿이고 행마다 붙는 번호가 없어, 서류와 항목을 묶음으로 바꾼다.
        Dataset("edinet_value", edinet.SERVICE, ("docID", "elementId"), unique=False),
        "일본 공시 서류에 든 값(재무제표의 숫자와 글)",
        (
            Condition(
                "doc_ids",
                "서류 번호(edinet_document의 docID. csvFlag가 1인 서류에만 값이 있음)",
                ("S100TR7I",),
                required=True,
                many=True,
                pattern="[A-Z0-9]{8}",
            ),
            Condition(
                "elements",
                "항목(요소 ID). 없으면 모든 항목",
                ("jppfs_cor:NetSales", "jppfs_cor:Assets"),
                many=True,
                pattern=r"[\w.-]+:[\w.-]+",
            ),
        ),
        _edinet_value,
    ),
)


# 금융감독원 금융상품 비교공시


def _finlife(
    options: bool, service: str, groups: list[str] | None = None, finance_cd: str | None = None
) -> list[Piece]:
    """권역마다 한 조각이다. `options`가 참이면 금리와 만기 같은 선택 사항의 행을 받는다."""

    def piece(group: str) -> Piece:
        added = {"service": service, "top_fin_grp_no": group}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = finlife.FinlifeClient(key, transport=send, limiter=limiter)
            found = client.search(service, group, finance_cd=finance_cd)
            rows = found.options if options else found.base
            return _with(added, _filled(("dcls_month", "fin_co_no"), rows))

        given = {} if finance_cd is None else {"finance_cd": finance_cd}
        return Piece({"service": service, "group": group, **given}, fetch)

    return [piece(group) for group in _unique(groups or finlife.default_groups(service))]


_FINLIFE_KEY = ("service", "top_fin_grp_no", "dcls_month", "fin_co_no")
_FINLIFE_CONDITIONS = (
    Condition(
        "service",
        "목록(" + ", ".join(f"{name} {title}" for name, title in finlife.SERVICES.items()) + ")",
        "depositProductsSearch",
        required=True,
        choices=tuple(finlife.SERVICES),
    ),
    Condition(
        "groups",
        "권역(" + ", ".join(f"{code} {title}" for code, title in finlife.GROUPS.items()) + ")",
        ("020000", "030300"),
        many=True,
        choices=tuple(finlife.GROUPS),
    ),
    Condition("finance_cd", "금융회사 코드나 이름", "0010001"),
)

_FINLIFE = (
    Collection(
        Dataset("finlife_product", finlife.SERVICE, _FINLIFE_KEY, unique=False),
        "금융회사와 금융상품",
        _FINLIFE_CONDITIONS,
        partial(_finlife, False),
    ),
    Collection(
        Dataset("finlife_option", finlife.SERVICE, _FINLIFE_KEY, unique=False),
        "금융상품의 금리와 만기 같은 선택 사항",
        _FINLIFE_CONDITIONS,
        partial(_finlife, True),
    ),
)


# FRED

#: 요청한 날에 따라 달라지는 칸. 남기면 값이 그대로여도 날마다 바뀐 행이 된다.
_FRED_TODAY = ("realtime_start", "realtime_end")


def _fred_observation(
    series_ids: list[str], frequency: str | None = None, **given: str
) -> list[Piece]:
    """시계열마다 한 조각이다. 단위나 주기가 다르면 다른 행으로 쌓는다."""
    options = dict(given) if frequency is None else {**given, "frequency": frequency}

    def piece(series_id: str) -> Piece:
        added = {
            "series_id": series_id,
            "units": given.get("units", "lin"),
            "frequency": frequency or "",
            "aggregation_method": given.get("aggregation_method", "avg") if frequency else "",
        }

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = fred.FredClient(key, transport=send, limiter=limiter)
            return _with(added, _without(_FRED_TODAY, client.observations(series_id, **options)))

        return Piece({"series_id": series_id, **options}, fetch)

    return [piece(name) for name in _unique_ignoring_case(series_ids)]


def _fred_series(text: str, max_rows: int | None = None) -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = fred.FredClient(key, transport=send, limiter=limiter)
        return _without(_FRED_TODAY, client.search(text, max_rows=max_rows))

    return [Piece({"text": text, "max_rows": max_rows}, fetch)]


_MAX_ROWS = Condition("max_rows", "받을 행의 최대 수", 100, number=True)

_FRED = (
    Collection(
        Dataset(
            "fred_observation",
            fred.SERVICE,
            ("series_id", "units", "frequency", "aggregation_method", "date"),
        ),
        "시계열의 관측값",
        (
            Condition(
                "series_ids",
                "시계열 ID",
                ("GDP", "UNRATE"),
                required=True,
                many=True,
            ),
            Condition("start", "시작일", "2020-01-01", pattern=_DASHED_DAY),
            Condition("end", "마지막 날", "2024-12-31", pattern=_DASHED_DAY),
            Condition("units", "단위 변환", "pc1", choices=tuple(sorted(fred.UNITS))),
            Condition("frequency", "낮출 주기", "a", choices=tuple(sorted(fred.FREQUENCIES))),
            Condition(
                "aggregation_method",
                "주기를 낮추는 방법. frequency와 함께 준다",
                "avg",
                choices=tuple(sorted(fred.AGGREGATION_METHODS)),
            ),
        ),
        _fred_observation,
    ),
    Collection(
        Dataset("fred_series", fred.SERVICE, ("id",)),
        "검색으로 찾은 시계열 목록",
        (Condition("text", "검색어", "gross domestic product", required=True), _MAX_ROWS),
        _fred_series,
    ),
)


# KOSIS

_KOSIS_CLASSES = tuple(f"C{level}" for level in range(1, kosis.MAX_OBJECT_LEVELS + 2))


def _kosis_statistic(
    org_id: str,
    tbl_id: str,
    itm_ids: list[str],
    obj_l1: list[str],
    prd_se: str,
    obj_ls: list[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    latest: int | None = None,
    interval: int | None = None,
) -> list[Piece]:
    period = {"start": start, "end": end, "latest": latest, "interval": interval}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = kosis.KosisClient(key, transport=send, limiter=limiter)
        rows = client.statistics_data(
            org_id,
            tbl_id,
            itm_id=itm_ids,
            obj_l1=obj_l1,
            obj_ls=obj_ls or (),
            prd_se=prd_se,
            start=start,
            end=end,
            latest=latest,
            interval=interval,
        )
        return _filled(_KOSIS_CLASSES, rows)

    conditions = {
        "org_id": org_id,
        "tbl_id": tbl_id,
        "itm_ids": itm_ids,
        "obj_l1": obj_l1,
        "obj_ls": obj_ls or [],
        "prd_se": prd_se,
    }
    given = {name: value for name, value in period.items() if value is not None}
    return [Piece({**conditions, **given}, fetch)]


def _kosis_search(keyword: str, page: int = 1, result_count: int = 100) -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = kosis.KosisClient(key, transport=send, limiter=limiter)
        rows = client.search(keyword, start_count=page, result_count=result_count)
        # 검색어와 검색 결과의 수는 통계표가 아니라 검색에 딸린 값이다.
        return _without(("QUERY", "STAT_DB_CNT"), rows)

    return [Piece({"keyword": keyword, "page": page, "result_count": result_count}, fetch)]


def _kosis_list(vw_cd: str, parent_list_id: str = "") -> list[Piece]:
    # 응답의 VW_CD와 겹치지 않는 칸 이름을 쓴다. SQLite는 열 이름의 대소문자를 가리지 않는다.
    added = {"view": vw_cd, "parent": parent_list_id}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = kosis.KosisClient(key, transport=send, limiter=limiter)
        return _with(added, client.statistics_list(vw_cd, parent_list_id))

    return [Piece({"vw_cd": vw_cd, "parent_list_id": parent_list_id}, fetch)]


_KOSIS = (
    Collection(
        Dataset(
            "kosis_statistic",
            kosis.SERVICE,
            ("ORG_ID", "TBL_ID", "PRD_SE", "PRD_DE", "ITM_ID", *_KOSIS_CLASSES),
            unique=False,
        ),
        "통계표의 값",
        (
            Condition("org_id", "기관코드(kosis_search에서 찾음)", "101", required=True),
            Condition("tbl_id", "통계표ID(kosis_search에서 찾음)", "DT_1IN1502", required=True),
            Condition("itm_ids", "항목 코드(ALL은 전체)", ("T100",), required=True, many=True),
            Condition("obj_l1", "분류1 코드(ALL은 전체)", ("00",), required=True, many=True),
            Condition(
                "prd_se",
                "수록주기(D 일, M 월, Q 분기, H·S 반기, Y 년, F 다년, IR 부정기)",
                "Y",
                required=True,
                choices=kosis.PERIODS,
            ),
            Condition("obj_ls", "분류2부터 분류8까지의 코드", ("0", "0"), many=True),
            Condition(
                "start",
                "시작 시점. end와 함께 준다. latest가 없으면 꼭 필요",
                "2020",
                pattern=r"\d{4,8}",
            ),
            Condition(
                "end",
                "끝 시점. start와 함께 준다. latest가 없으면 꼭 필요",
                "2024",
                pattern=r"\d{4,8}",
            ),
            Condition(
                "latest",
                "최근 시점의 수. start와 end가 없으면 꼭 필요",
                3,
                number=True,
                in_example=True,
            ),
            Condition("interval", "시점 사이의 간격", 1, number=True),
        ),
        _kosis_statistic,
    ),
    Collection(
        Dataset("kosis_search", kosis.SERVICE, ("ORG_ID", "TBL_ID"), unique=False),
        "검색으로 찾은 통계표 목록",
        (
            Condition("keyword", "검색어", "인구", required=True),
            Condition("page", "결과의 쪽 번호(기본 1)", 1, number=True),
            Condition("result_count", "한 쪽의 결과 수(기본 100)", 100, number=True),
        ),
        _kosis_search,
    ),
    Collection(
        Dataset("kosis_list", kosis.SERVICE, ("view", "parent"), unique=False),
        "통계목록의 한 단계",
        (
            Condition("vw_cd", "서비스뷰 코드", "MT_ZTITLE", required=True),
            Condition("parent_list_id", "윗 목록의 ID. 없으면 맨 위", "A"),
        ),
        _kosis_list,
    ),
)


# KRX


def _krx(api_id: str, start: str, end: str | None = None) -> list[Piece]:
    """토·일을 뺀 하루마다 한 조각이다."""

    def piece(day: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = krx.KrxClient(key, transport=send, limiter=limiter)
            return _with({"date": day}, client.daily(api_id, day))

        return Piece({"date": day}, fetch)

    days = krx.weekdays(start, end or start)
    if not days:
        raise ValueError("받을 날이 없습니다. 토요일과 일요일은 받지 않습니다.")
    return [piece(day) for day in days]


_KRX = tuple(
    Collection(
        Dataset(f"krx_{api_id.replace('/', '_')}", krx.SERVICE, ("date",), unique=False),
        title,
        (
            Condition("start", "첫날", "20241202", required=True, pattern=_DAY),
            Condition(
                "end",
                f"마지막 날(최대 {krx.MAX_DAYS}일). 없으면 하루",
                "20241206",
                pattern=_DAY,
            ),
        ),
        partial(_krx, api_id),
    )
    for api_id, title in krx.APIS.items()
)


# 국가법령정보


def _law(
    target: str,
    query: str | None = None,
    search_scope: int | None = None,
    sort: str | None = None,
    filters: list[str] | None = None,
    max_rows: int | None = None,
) -> list[Piece]:
    extra = dict(_pair(item) for item in filters or [])

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = law_go_kr.LawClient(key, transport=send, limiter=limiter)
        rows = client.search(
            target,
            query=query,
            search_scope=search_scope,
            sort=sort,
            max_rows=max_rows,
            filters=extra,
        )
        # `id`는 검색 결과 안의 차례다.
        return _without(("id",), rows)

    given = {
        "query": query,
        "search_scope": search_scope,
        "sort": sort,
        "filters": filters,
        "max_rows": max_rows,
    }
    return [Piece({name: value for name, value in given.items() if value is not None}, fetch)]


def _pair(item: str) -> tuple[str, str]:
    """`이름=값`을 나눈다."""
    name, separator, value = item.partition("=")
    if not separator:
        raise ValueError("filters: 이름=값 모양이어야 합니다.")
    return name.strip(), value


#: 대상마다 (목록의 이름, 행 하나를 가리키는 번호의 칸).
_LAW_TARGETS = {
    "law": ("법령 목록", "법령일련번호"),
    "prec": ("판례 목록", "판례일련번호"),
    "admrul": ("행정규칙 목록", "행정규칙일련번호"),
    "ordin": ("자치법규 목록", "자치법규일련번호"),
    "expc": ("법령해석례 목록", "법령해석례일련번호"),
}
_LAW_IDS = Condition(
    "ids",
    "법령ID 여섯 자리(law_law에서 찾음)",
    ("001234",),
    required=True,
    many=True,
    pattern=r"\d{6}",
)


def _law_text(ids: list[str]) -> list[Piece]:
    """법령마다 한 조각이다."""

    def piece(law_id: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = law_text.LawTextClient(key, transport=send, limiter=limiter)
            return client.text(law_id)

        return Piece({"id": law_id}, fetch)

    return [piece(law_id) for law_id in _unique(ids)]


_LAW_SEARCH = tuple(
    Collection(
        Dataset(f"law_{target}", law_go_kr.SERVICE, (number,), unique=False),
        title,
        (
            Condition("query", "검색어", "자동차"),
            Condition(
                "search_scope",
                f"검색 범위(1 이름, 2 본문{', 3 참조판례' if target == 'prec' else ''})",
                1,
                number=True,
            ),
            Condition("sort", "정렬(ddes 날짜 내림차순 등)", "ddes"),
            Condition("filters", "대상마다 있는 추가 조건(이름=값)", ("org=1613000",), many=True),
            _MAX_ROWS,
        ),
        partial(_law, target),
    )
    for target, (title, number) in _LAW_TARGETS.items()
)
_LAW = (
    *_LAW_SEARCH,
    Collection(
        Dataset("law_text", law_go_kr.SERVICE, ("법령ID",), unique=False),
        "법령의 현재 전문(조문과 부칙을 부분마다 나눔)",
        (_LAW_IDS,),
        _law_text,
    ),
)


# OpenDART

_CORP_CODE = r"\d{8}"


def _dart_corp_code() -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        return [*opendart.OpenDartClient(key, transport=send, limiter=limiter).corp_codes()]

    return [Piece({}, fetch)]


def _dart_company(corp_codes: list[str]) -> list[Piece]:
    """회사마다 한 조각이다."""

    def piece(corp_code: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            company = client.company(corp_code)
            return _with({"corp_code": corp_code}, [company]) if company else []

        return Piece({"corp_code": corp_code}, fetch)

    return [piece(code) for code in _unique(corp_codes)]


def _calendar_date(value: str) -> datetime.date:
    """`YYYYMMDD`가 달력에 있는 날짜인지 확인한다."""
    try:
        return datetime.date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:
        raise ValueError("달력에 없는 날짜입니다.") from None


#: 고유번호를 주지 않은 OpenDART 공시 검색이 한 번에 받는 기간(개월).
_DART_RANGE_MONTHS = 3
_ONE_DAY = datetime.timedelta(days=1)


def _months_after(day: datetime.date, months: int) -> datetime.date:
    """`day`에서 몇 달 뒤의 같은 날. 그런 날이 없으면 그 달의 마지막 날."""
    total = day.month - 1 + months
    year, month = day.year + total // 12, total % 12 + 1
    last_day = (datetime.date(year + month // 12, month % 12 + 1, 1) - _ONE_DAY).day
    return datetime.date(year, month, min(day.day, last_day))


def _dart_ranges(first: datetime.date, last: datetime.date) -> list[tuple[str, str]]:
    """고유번호 없이 받을 때 쓰는, 3개월을 넘지 않는 기간의 목록."""
    ranges: list[tuple[str, str]] = []
    start = first
    while start <= last:
        finish = min(last, _months_after(start, _DART_RANGE_MONTHS) - _ONE_DAY)
        ranges.append((start.strftime("%Y%m%d"), finish.strftime("%Y%m%d")))
        start = finish + _ONE_DAY
    return ranges


def _dart_disclosure(
    corp_code: str | None = None,
    bgn_de: str | None = None,
    end_de: str | None = None,
    pblntf_ty: str | None = None,
) -> list[Piece]:
    first = None if bgn_de is None else _calendar_date(bgn_de)
    last = None if end_de is None else _calendar_date(end_de)
    if first is not None and last is not None and last < first:
        raise ValueError("end_de는 bgn_de보다 앞설 수 없습니다.")

    def piece(left: str | None, right: str | None) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            return client.disclosures(
                corp_code=corp_code, bgn_de=left, end_de=right, pblntf_ty=pblntf_ty
            )

        given = {"corp_code": corp_code, "bgn_de": left, "end_de": right, "pblntf_ty": pblntf_ty}
        return Piece({name: value for name, value in given.items() if value is not None}, fetch)

    if corp_code is None and first is not None and last is not None:
        # 고유번호가 없는 검색은 서비스가 3개월까지만 받으므로 기간을 나눈다.
        return [piece(left, right) for left, right in _dart_ranges(first, last)]
    return [piece(bgn_de, end_de)]


def _dart_statement(
    corp_codes: list[str],
    bsns_years: list[str],
    reprt_code: str = opendart.DEFAULT_REPORT_CODE,
    fs_div: str = "CFS",
) -> list[Piece]:
    """회사와 사업연도마다 한 조각이다."""

    def piece(corp_code: str, bsns_year: str) -> Piece:
        added = {
            "corp_code": corp_code,
            "bsns_year": bsns_year,
            "reprt_code": reprt_code,
            "fs_div": fs_div,
        }

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            rows = client.financial_statements(corp_code, bsns_year, reprt_code, fs_div)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code, year) for code in _unique(corp_codes) for year in _unique(bsns_years)]


_CORP_CODES = Condition(
    "corp_codes",
    "고유번호 8자리(opendart_corp_code에서 찾음)",
    ("00126380",),
    required=True,
    many=True,
    pattern=_CORP_CODE,
)

_REPORT_BSNS_YEARS = Condition(
    "bsns_years",
    "사업연도",
    ("2023", "2024"),
    required=True,
    many=True,
    pattern=_YEAR,
)
_REPORT_REPRT_CODE = Condition(
    "reprt_code",
    "보고서("
    + ", ".join(f"{code} {title}" for code, title in opendart.REPORT_CODES.items())
    + "). 기본은 사업보고서",
    opendart.DEFAULT_REPORT_CODE,
    choices=tuple(opendart.REPORT_CODES),
)
_DART_IDX_CL_CODE = Condition(
    "idx_cl_code",
    "지표분류("
    + ", ".join(f"{code} {title}" for code, title in opendart.INDEX_CODES.items())
    + ")",
    "M210000",
    required=True,
    choices=tuple(opendart.INDEX_CODES),
)
_REPORT_BGN_DE = Condition("bgn_de", "접수 시작일", "20240101", required=True, pattern=_DAY)
_REPORT_END_DE = Condition("end_de", "접수 마지막 날", "20241231", required=True, pattern=_DAY)


def _dart_report_year(
    name: str,
    corp_codes: list[str],
    bsns_years: list[str],
    reprt_code: str = opendart.DEFAULT_REPORT_CODE,
) -> list[Piece]:
    """보고서 한 API — 회사와 사업연도마다 한 조각이다."""

    def piece(corp_code: str, bsns_year: str) -> Piece:
        added = {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            rows = client.report(name, corp_code, bsns_year=bsns_year, reprt_code=reprt_code)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code, year) for code in _unique(corp_codes) for year in _unique(bsns_years)]


def _dart_report_index(
    name: str,
    corp_codes: list[str],
    bsns_years: list[str],
    idx_cl_code: str,
    reprt_code: str = opendart.DEFAULT_REPORT_CODE,
) -> list[Piece]:
    """지표 보고서 한 API — 회사와 사업연도마다 지표분류를 더해 한 조각이다."""

    def piece(corp_code: str, bsns_year: str) -> Piece:
        added = {
            "corp_code": corp_code,
            "bsns_year": bsns_year,
            "reprt_code": reprt_code,
            "idx_cl_code": idx_cl_code,
        }

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            rows = client.report(
                name,
                corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                idx_cl_code=idx_cl_code,
            )
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code, year) for code in _unique(corp_codes) for year in _unique(bsns_years)]


def _dart_report_company(name: str, corp_codes: list[str]) -> list[Piece]:
    """보고서 한 API — 회사마다 한 조각이다."""

    def piece(corp_code: str) -> Piece:
        added = {"corp_code": corp_code}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            rows = client.report(name, corp_code)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code) for code in _unique(corp_codes)]


def _dart_report_period(name: str, corp_codes: list[str], bgn_de: str, end_de: str) -> list[Piece]:
    """기간 보고서 한 API — 회사마다 한 조각이다."""
    if _calendar_date(end_de) < _calendar_date(bgn_de):
        raise ValueError("end_de는 bgn_de보다 앞설 수 없습니다.")

    def piece(corp_code: str) -> Piece:
        added = {"corp_code": corp_code, "bgn_de": bgn_de, "end_de": end_de}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            rows = client.report(name, corp_code, bgn_de=bgn_de, end_de=end_de)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code) for code in _unique(corp_codes)]


_REPORT_YEAR_DATASETS = tuple(
    Collection(
        Dataset(
            f"opendart_{name}",
            opendart.SERVICE,
            ("corp_code", "bsns_year", "reprt_code"),
            unique=False,
        ),
        api.title,
        (_CORP_CODES, _REPORT_BSNS_YEARS, _REPORT_REPRT_CODE),
        partial(_dart_report_year, name),
    )
    for name, api in opendart.REPORT_APIS.items()
    if api.kind == "year"
)
_REPORT_INDEX_DATASETS = tuple(
    Collection(
        Dataset(
            f"opendart_{name}",
            opendart.SERVICE,
            ("corp_code", "bsns_year", "reprt_code", "idx_cl_code"),
            unique=False,
        ),
        api.title,
        (_CORP_CODES, _REPORT_BSNS_YEARS, _REPORT_REPRT_CODE, _DART_IDX_CL_CODE),
        partial(_dart_report_index, name),
    )
    for name, api in opendart.REPORT_APIS.items()
    if api.kind == "index"
)
_REPORT_COMPANY_DATASETS = tuple(
    Collection(
        Dataset(f"opendart_{name}", opendart.SERVICE, ("corp_code",), unique=False),
        api.title,
        (_CORP_CODES,),
        partial(_dart_report_company, name),
    )
    for name, api in opendart.REPORT_APIS.items()
    if api.kind == "company"
)
_REPORT_PERIOD_DATASETS = tuple(
    Collection(
        Dataset(f"opendart_{name}", opendart.SERVICE, ("corp_code", "rcept_no"), unique=False),
        api.title,
        (_CORP_CODES, _REPORT_BGN_DE, _REPORT_END_DE),
        partial(_dart_report_period, name),
    )
    for name, api in opendart.REPORT_APIS.items()
    if api.kind == "period"
)


# 증권신고서(DS006)와 보수 보고서 Ver 2.0 — 응답이 그룹과 겹친 목록으로 되어 있다.

_REG_BGN_DE = Condition("bgn_de", "접수 시작일", "20240101", required=True, pattern=_DAY)
_REG_END_DE = Condition("end_de", "접수 마지막 날", "20241231", required=True, pattern=_DAY)


def _dart_registration(
    endpoint: str, title: str, corp_codes: list[str], bgn_de: str, end_de: str
) -> list[Piece]:
    """증권신고서 한 그룹 — 회사마다 한 조각이다."""
    if _calendar_date(end_de) < _calendar_date(bgn_de):
        raise ValueError("end_de는 bgn_de보다 앞설 수 없습니다.")

    def piece(corp_code: str) -> Piece:
        added = {"corp_code": corp_code, "bgn_de": bgn_de, "end_de": end_de}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart_nested.OpenDartNestedClient(key, transport=send, limiter=limiter)
            rows = client.registration_group(endpoint, title, corp_code, bgn_de, end_de)
            return _with({"corp_code": corp_code}, rows)

        return Piece(added, fetch)

    return [piece(code) for code in _unique(corp_codes)]


def _dart_pay(
    endpoint: str,
    corp_codes: list[str],
    bsns_years: list[str],
    reprt_code: str = opendart.DEFAULT_REPORT_CODE,
) -> list[Piece]:
    """보수 보고서 한 API — 회사와 사업연도마다 한 조각이다."""

    def piece(corp_code: str, bsns_year: str) -> Piece:
        added = {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code}

        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart_nested.OpenDartNestedClient(key, transport=send, limiter=limiter)
            rows = client.pay(endpoint, corp_code, bsns_year, reprt_code)
            return _with(added, rows)

        return Piece(added, fetch)

    return [piece(code, year) for code in _unique(corp_codes) for year in _unique(bsns_years)]


_DART_REGISTRATION_GROUPS = tuple(
    Collection(
        # 한 접수의 그룹 행을 한 묶음으로 바꾼다.
        Dataset(group.dataset, opendart.SERVICE, ("corp_code", "rcept_no"), unique=False),
        f"증권신고서 {api.label} — {group.title}",
        (_CORP_CODES, _REG_BGN_DE, _REG_END_DE),
        partial(_dart_registration, endpoint, group.title),
    )
    for endpoint, api in opendart_nested.REGISTRATION_APIS.items()
    for group in api.groups
)

_DART_PAY = tuple(
    Collection(
        # 같은 요청의 사람 행들을 한 묶음으로 바꾼다.
        Dataset(
            api.dataset,
            opendart.SERVICE,
            ("corp_code", "bsns_year", "reprt_code"),
            unique=False,
        ),
        f"{api.label} (Ver 2.0)",
        (
            _CORP_CODES,
            Condition("bsns_years", "사업연도", ("2026",), required=True, many=True, pattern=_YEAR),
            Condition(
                "reprt_code",
                "보고서("
                + ", ".join(f"{code} {title}" for code, title in opendart.REPORT_CODES.items())
                + "). 기본은 사업보고서",
                opendart.DEFAULT_REPORT_CODE,
                choices=tuple(opendart.REPORT_CODES),
            ),
        ),
        partial(_dart_pay, endpoint),
    )
    for endpoint, api in opendart_nested.PAY_APIS.items()
)

_OPENDART = (
    Collection(
        Dataset("opendart_corp_code", opendart.SERVICE, ("corp_code",)),
        "회사의 고유번호 목록",
        (),
        _dart_corp_code,
    ),
    Collection(
        Dataset("opendart_company", opendart.SERVICE, ("corp_code",)),
        "기업 개황",
        (_CORP_CODES,),
        _dart_company,
    ),
    Collection(
        Dataset("opendart_disclosure", opendart.SERVICE, ("rcept_no", "corp_code")),
        "공시 목록",
        (
            Condition("corp_code", "고유번호 8자리", "00126380", pattern=_CORP_CODE),
            Condition("bgn_de", "접수 시작일", "20240101", pattern=_DAY),
            Condition("end_de", "접수 마지막 날", "20241231", pattern=_DAY),
            Condition("pblntf_ty", "공시 유형(A 정기공시 등)", "A", pattern="[A-J]"),
        ),
        _dart_disclosure,
    ),
    Collection(
        Dataset(
            "opendart_financial_statement",
            opendart.SERVICE,
            ("corp_code", "bsns_year", "reprt_code", "fs_div"),
            unique=False,
        ),
        "전체 재무제표",
        (
            _CORP_CODES,
            Condition(
                "bsns_years",
                "사업연도",
                ("2023", "2024"),
                required=True,
                many=True,
                pattern=_YEAR,
            ),
            Condition(
                "reprt_code",
                "보고서("
                + ", ".join(f"{code} {title}" for code, title in opendart.REPORT_CODES.items())
                + "). 기본은 사업보고서",
                opendart.DEFAULT_REPORT_CODE,
                choices=tuple(opendart.REPORT_CODES),
            ),
            Condition("fs_div", "CFS 연결(기본), OFS 개별", "CFS", choices=opendart.FS_DIVISIONS),
        ),
        _dart_statement,
    ),
    *_REPORT_YEAR_DATASETS,
    *_REPORT_INDEX_DATASETS,
    *_REPORT_COMPANY_DATASETS,
    *_REPORT_PERIOD_DATASETS,
)


# 열린재정


def _openfiscal_revenue_structure(acnt_yr: str) -> list[Piece]:
    added = {"ACNT_YR": acnt_yr}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = openfiscal.OpenFiscalClient(key, transport=send, limiter=limiter)
        rows = client.rows(openfiscal.REVENUE_STRUCTURE, ACNT_YR=acnt_yr)
        return _with(added, rows)

    return [Piece({"acnt_yr": acnt_yr}, fetch)]


def _openfiscal_national_tax_revenue(acnt_yr: str) -> list[Piece]:
    added = {"ACNT_YR": acnt_yr}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = openfiscal.OpenFiscalClient(key, transport=send, limiter=limiter)
        rows = client.rows(openfiscal.NATIONAL_TAX_REVENUE, ACNT_YR=acnt_yr)
        return _with(added, rows)

    return [Piece({"acnt_yr": acnt_yr}, fetch)]


def _openfiscal_budget_by_program(fscl_yy: str) -> list[Piece]:
    added = {"FSCL_YY": fscl_yy}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = openfiscal.OpenFiscalClient(key, transport=send, limiter=limiter)
        rows = client.rows(openfiscal.BUDGET_BY_PROGRAM, FSCL_YY=fscl_yy)
        return _with(added, rows)

    return [Piece({"fscl_yy": fscl_yy}, fetch)]


def _openfiscal_spending_of_programs(fscl_yy: str, offc_cd: str) -> list[Piece]:
    added = {"FSCL_YY": fscl_yy, "OFFC_CD": offc_cd}

    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = openfiscal.OpenFiscalClient(key, transport=send, limiter=limiter)
        rows = client.rows(openfiscal.SPENDING_OF_PROGRAMS, FSCL_YY=fscl_yy, OFFC_CD=offc_cd)
        return _with(added, rows)

    return [Piece({"fscl_yy": fscl_yy, "offc_cd": offc_cd}, fetch)]


def _openfiscal_year(api_name: str, oj_yy: str) -> list[Piece]:
    # 요청한 해를 덧씌우지 않는다. 서비스가 조건을 무시해도 행의 해는 응답의 것이 남는다.
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        client = openfiscal.OpenFiscalClient(key, transport=send, limiter=limiter)
        return client.rows(api_name, OJ_YY=oj_yy)

    return [Piece({"oj_yy": oj_yy}, fetch)]


def _openfiscal_national_debt(oj_yy: str) -> list[Piece]:
    return _openfiscal_year(openfiscal.NATIONAL_DEBT, oj_yy)


def _openfiscal_state_property(oj_yy: str) -> list[Piece]:
    return _openfiscal_year(openfiscal.STATE_PROPERTY, oj_yy)


_OPENFISCAL = (
    Collection(
        Dataset("openfiscal_revenue_structure", openfiscal.SERVICE, ("ACNT_YR",), unique=False),
        "재정수입구조(본예산 총수입 기준)",
        (Condition("acnt_yr", "회계연도", "2024", required=True, pattern=_YEAR),),
        _openfiscal_revenue_structure,
    ),
    Collection(
        Dataset("openfiscal_national_tax_revenue", openfiscal.SERVICE, ("ACNT_YR",), unique=False),
        "국세수입추이",
        (Condition("acnt_yr", "회계연도", "2024", required=True, pattern=_YEAR),),
        _openfiscal_national_tax_revenue,
    ),
    Collection(
        Dataset("openfiscal_budget_by_program", openfiscal.SERVICE, ("FSCL_YY",), unique=False),
        "세부사업 예산편성현황(총액)",
        (Condition("fscl_yy", "회계연도", "2026", required=True, pattern=_YEAR),),
        _openfiscal_budget_by_program,
    ),
    Collection(
        Dataset(
            "openfiscal_spending_of_programs",
            openfiscal.SERVICE,
            ("FSCL_YY", "OFFC_CD"),
            unique=False,
        ),
        "월별 지출집행상황",
        (
            Condition("fscl_yy", "회계연도", "2024", required=True, pattern=_YEAR),
            Condition(
                "offc_cd",
                "소관코드(숫자 3자리, 예: 기획재정부 069)",
                "069",
                required=True,
                pattern=r"\d{3}",
            ),
        ),
        _openfiscal_spending_of_programs,
    ),
    Collection(
        Dataset("openfiscal_national_debt", openfiscal.SERVICE, ("OJ_YY",), unique=False),
        "국가채무",
        (Condition("oj_yy", "기준년도", "2024", required=True, pattern=_YEAR),),
        _openfiscal_national_debt,
    ),
    Collection(
        Dataset("openfiscal_state_property", openfiscal.SERVICE, ("OJ_YY",), unique=False),
        "국유재산현황",
        (Condition("oj_yy", "기준년도", "2024", required=True, pattern=_YEAR),),
        _openfiscal_state_property,
    ),
)


# 미국 SEC


def _sec_ticker() -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
        return sec.SecClient(key, transport=send, limiter=limiter).tickers()

    return [Piece({}, fetch)]


def _sec_company(ciks: list[str]) -> list[Piece]:
    """회사마다 한 조각이다."""

    def piece(cik: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            company = sec.SecClient(key, transport=send, limiter=limiter).company(cik)
            return [company] if company else []

        return Piece({"cik": cik}, fetch)

    return [piece(cik) for cik in _unique(map(sec.cik_code, ciks))]


def _sec_filing(
    ciks: list[str],
    forms: list[str] | None = None,
    start: str | None = None,
    end: str | None = None,
) -> list[Piece]:
    """회사마다 한 조각이다."""
    options = {"forms": forms, "start": start, "end": end}
    given = {name: value for name, value in options.items() if value is not None}

    def piece(cik: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = sec.SecClient(key, transport=send, limiter=limiter)
            return client.filings(cik, forms=forms, start=start, end=end)

        return Piece({"cik": cik, **given}, fetch)

    return [piece(cik) for cik in _unique(map(sec.cik_code, ciks))]


def _sec_fact(ciks: list[str], concepts: list[str] | None = None) -> list[Piece]:
    """회사마다 한 조각이다. 항목을 주면 회사와 항목마다 한 조각이다."""

    def piece(cik: str, concept: str | None) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            return sec.SecClient(key, transport=send, limiter=limiter).facts(cik, concept)

        given = {} if concept is None else {"concept": concept}
        return Piece({"cik": cik, **given}, fetch)

    wanted: list[str | None] = [None] if concepts is None else [*_unique(concepts)]
    return [piece(cik, name) for cik in _unique(map(sec.cik_code, ciks)) for name in wanted]


def _sec_frame(concepts: list[str], periods: list[str], unit: str = "USD") -> list[Piece]:
    """항목과 기간마다 한 조각이다."""

    def piece(concept: str, period: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = sec.SecClient(key, transport=send, limiter=limiter)
            return client.frame(concept, period, unit)

        return Piece({"concept": concept, "period": period, "unit": unit}, fetch)

    return [piece(concept, period) for concept in _unique(concepts) for period in _unique(periods)]


_CIKS = Condition(
    "ciks",
    "CIK(SEC가 회사에 붙이는 번호. sec_ticker나 www.sec.gov/search-filings에서 찾음)",
    ("320193",),
    required=True,
    many=True,
    pattern=r"\d{1,10}",
)
_CONCEPT_TEXT = "항목(분류 체계/이름)"
_CONCEPT_EXAMPLE = ("us-gaap/Assets",)

_SEC = (
    Collection(
        # 한 회사에 종목 기호가 여럿일 수 있고 바뀌기도 해서, 회사 하나를 묶음으로 바꾼다.
        Dataset("sec_ticker", sec.WWW_SERVICE, ("cik",), unique=False),
        "미국 기업 목록(회사의 이름, 종목 기호, 거래소, CIK 번호)",
        (),
        _sec_ticker,
    ),
    Collection(
        Dataset("sec_company", sec.SERVICE, ("cik",)),
        "미국 상장사와 공시를 낸 사람의 정보",
        (_CIKS,),
        _sec_company,
    ),
    Collection(
        Dataset("sec_filing", sec.SERVICE, ("cik", "accessionNumber")),
        "미국 공시 목록",
        (
            _CIKS,
            Condition(
                "forms", "서식(10-K 연간, 10-Q 분기, 8-K 수시 등)", ("10-K", "10-Q"), many=True
            ),
            Condition("start", "제출한 첫날. 없으면 처음부터", "2024-01-01", pattern=_DASHED_DAY),
            Condition("end", "제출한 마지막 날", "2024-12-31", pattern=_DASHED_DAY),
        ),
        _sec_filing,
    ),
    Collection(
        # 행마다의 번호가 없고 기간의 첫날도 빌 수 있어, 회사의 항목 하나를 묶음으로 바꾼다.
        Dataset("sec_fact", sec.SERVICE, ("cik", "taxonomy", "tag"), unique=False),
        "미국 회사가 재무제표에 적은 값(XBRL)",
        (
            _CIKS,
            Condition(
                "concepts", f"{_CONCEPT_TEXT}. 없으면 모든 항목", _CONCEPT_EXAMPLE, many=True
            ),
        ),
        _sec_fact,
    ),
    Collection(
        Dataset("sec_frame", sec.SERVICE, ("taxonomy", "tag", "unit", "frame"), unique=False),
        "한 항목의 한 기간 값을 미국 회사마다 하나씩",
        (
            Condition("concepts", _CONCEPT_TEXT, _CONCEPT_EXAMPLE, required=True, many=True),
            Condition(
                "periods",
                "기간(CY2023 한 해, CY2023Q4 한 분기, CY2023Q4I 분기 끝의 잔액)",
                ("CY2023Q4I",),
                required=True,
                many=True,
            ),
            Condition("unit", "단위(기본 USD. 주당 금액은 USD/shares)", "USD"),
        ),
        _sec_frame,
    ),
    *_DART_REGISTRATION_GROUPS,
    *_DART_PAY,
)


# 공시 원본(XBRL)


def originals_folder(folder: str | None = None) -> Path:
    """원본을 두는 폴더. 조건으로 정하지 않았으면 데이터 폴더의 `filings`다."""
    return default_folder() if folder is None else Path(folder)


def _dashed_date(value: str) -> datetime.date:
    """`YYYY-MM-DD`가 달력에 있는 날짜인지 확인한다."""
    return _calendar_date(value.replace("-", ""))


def _original_dates(start: str | None, end: str | None) -> tuple[datetime.date, datetime.date]:
    """원본을 받을 기간을 확인한다. 처음과 끝이 모두 있어야 이어받을 때 똑같이 나눌 수 있다."""
    if start is None or end is None:
        raise ValueError("원본을 받으려면 start와 end 조건이 모두 필요합니다.")
    first, last = _dashed_date(start), _dashed_date(end)
    if last < first:
        raise ValueError("end는 start보다 앞설 수 없습니다.")
    return first, last


def _opendart_xbrl(
    start: str | None = None,
    end: str | None = None,
    corp_codes: list[str] | None = None,
    reports: list[str] | None = None,
    folder: str | None = None,
) -> list[Piece]:
    """접수한 날마다 한 조각이다. 회사를 주면 회사마다 한 조각이다."""
    first, last = _original_dates(start, end)
    given = {} if reports is None else {"reports": reports}

    def piece(
        corp_code: str | None, left: datetime.date, right: datetime.date, named: dict[str, object]
    ) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = opendart.OpenDartClient(key, transport=send, limiter=limiter)
            listed = client.disclosures(
                corp_code=corp_code,
                bgn_de=left.strftime("%Y%m%d"),
                end_de=right.strftime("%Y%m%d"),
                pblntf_ty="A",
            )
            return opendart_originals(
                client, FilingStore(originals_folder(folder)), listed, reports
            )

        return Piece({**named, **given}, fetch)

    if corp_codes is None:
        days = [first + _ONE_DAY * number for number in range((last - first).days + 1)]
        return [piece(None, day, day, {"date": day.isoformat()}) for day in days]
    return [
        piece(code, first, last, {"corp_code": code, "start": start, "end": end})
        for code in _unique(corp_codes)
    ]


def _dart_xbrl_taxonomy(sj_divs: list[str] | None = None) -> list[Piece]:
    """재무제표 구분마다 한 조각이다."""

    def piece(sj_div: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            return opendart.OpenDartClient(key, transport=send, limiter=limiter).xbrl_taxonomy(
                sj_div
            )

        return Piece({"sj_div": sj_div}, fetch)

    return [piece(name) for name in _unique(sj_divs or opendart.TAXONOMY_STATEMENTS)]


def _sec_xbrl(
    ciks: list[str],
    start: str | None = None,
    end: str | None = None,
    forms: list[str] | None = None,
    folder: str | None = None,
) -> list[Piece]:
    """회사마다 한 조각이다."""
    first, last = (day.isoformat() for day in _original_dates(start, end))
    wanted = list(sec.PERIODIC_FORMS) if forms is None else forms
    given = {} if forms is None else {"forms": forms}

    def piece(cik: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, key: str) -> _Rows:
            client = sec.SecClient(key, transport=send, limiter=limiter)
            store = FilingStore(originals_folder(folder))
            return sec_originals(client, store, cik, wanted, first, last)

        return Piece({"cik": cik, "start": first, "end": last, **given}, fetch)

    return [piece(cik) for cik in _unique(map(sec.cik_code, ciks))]


_ORIGINAL_KEY = ("company_id", "filing_id")
_ORIGINAL_START = Condition(
    "start",
    "접수한 첫날. 없으면 마지막으로 끝낸 수집에 이어서 받으므로, 처음 모을 때는 준다",
    "2024-10-31",
    pattern=_DASHED_DAY,
    in_example=True,
)
_ORIGINAL_END = Condition(
    "end", "접수한 마지막 날. 없으면 오늘", "2024-11-01", pattern=_DASHED_DAY, in_example=True
)
_ORIGINAL_FOLDER = Condition(
    "folder", "원본을 둘 폴더. 없으면 데이터 폴더의 filings", "~/filings", folder=True
)

_OPENDART_XBRL = (
    Collection(
        Dataset("opendart_xbrl", opendart.SERVICE, _ORIGINAL_KEY),
        "정기보고서의 재무제표 원본(XBRL) 파일",
        (
            _ORIGINAL_START,
            _ORIGINAL_END,
            Condition(
                "corp_codes",
                "고유번호 8자리(opendart_corp_code에서 찾음). 없으면 모든 회사",
                ("00126380",),
                many=True,
                pattern=_CORP_CODE,
            ),
            Condition(
                "reports",
                "보고서 종류. 없으면 모두",
                opendart.PERIODIC_REPORTS[:1],
                many=True,
                choices=opendart.PERIODIC_REPORTS,
            ),
            _ORIGINAL_FOLDER,
        ),
        _opendart_xbrl,
        originals=True,
    ),
    Collection(
        # 같은 계정이 한 재무제표에 되풀이될 수 있어, 재무제표 구분 하나를 묶음으로 바꾼다.
        Dataset("opendart_xbrl_taxonomy", opendart.SERVICE, ("sj_div",), unique=False),
        "XBRL 표준 계정의 이름",
        (
            Condition(
                "sj_divs",
                "재무제표 구분(BS1 연결 재무상태표 등, OpenDART 개발 가이드에 있음). 없으면 모두",
                ("BS1",),
                many=True,
                pattern=r"[A-Z]+\d",
                in_example=True,
            ),
        ),
        _dart_xbrl_taxonomy,
    ),
)
_SEC_XBRL = (
    Collection(
        Dataset("sec_xbrl", sec.SERVICE, _ORIGINAL_KEY, also=(sec.WWW_SERVICE,)),
        "미국 공시의 재무제표 원본(XBRL) 파일",
        (
            _CIKS,
            _ORIGINAL_START,
            _ORIGINAL_END,
            Condition(
                "forms",
                "서식. 수정 보고서(10-K/A 등)도 함께 받는다. 없으면 "
                + ", ".join(sec.PERIODIC_FORMS),
                ("10-K",),
                many=True,
            ),
            _ORIGINAL_FOLDER,
        ),
        _sec_xbrl,
        originals=True,
    ),
)


# 대만 증권거래소


def _twse(read: Callable[[twse.TwseClient], _Rows]) -> list[Piece]:
    """자료 하나를 통째로 받는 한 조각이다."""

    def fetch(send: Sender, limiter: RateLimiter, _key: str) -> _Rows:
        rows = read(twse.TwseClient(transport=send, limiter=limiter))
        return _without((twse.REPORT_DATE,), rows)

    return [Piece({}, fetch)]


def _twse_statement(
    read: Callable[[twse.TwseClient, str], _Rows], industries: list[str] | None = None
) -> list[Piece]:
    """업종마다 한 조각이다."""

    def piece(industry: str) -> Piece:
        def fetch(send: Sender, limiter: RateLimiter, _key: str) -> _Rows:
            rows = read(twse.TwseClient(transport=send, limiter=limiter), industry)
            return _with({"industry": industry}, _without((twse.REPORT_DATE,), rows))

        return Piece({"industry": industry}, fetch)

    return [piece(name) for name in _unique(industries or twse.INDUSTRIES)]


_TWSE_QUARTER = ("公司代號", "年度", "季別")
_TWSE_INDUSTRIES = Condition(
    "industries",
    "업종("
    + ", ".join(f"{code} {title}" for code, title in twse.INDUSTRIES.items())
    + "). 없으면 모든 업종",
    ("ci", "fh"),
    many=True,
    choices=tuple(twse.INDUSTRIES),
)

_TWSE = (
    Collection(
        Dataset("twse_company", twse.SERVICE, ("公司代號",)),
        "대만 상장사 목록",
        (),
        partial(_twse, twse.TwseClient.companies),
    ),
    Collection(
        Dataset("twse_income_statement", twse.SERVICE, _TWSE_QUARTER),
        "대만 상장사의 최근 분기 손익계산서",
        (_TWSE_INDUSTRIES,),
        partial(_twse_statement, twse.TwseClient.income_statements),
    ),
    Collection(
        Dataset("twse_balance_sheet", twse.SERVICE, _TWSE_QUARTER),
        "대만 상장사의 최근 분기 재무상태표",
        (_TWSE_INDUSTRIES,),
        partial(_twse_statement, twse.TwseClient.balance_sheets),
    ),
    Collection(
        Dataset("twse_monthly_revenue", twse.SERVICE, ("公司代號", "資料年月")),
        "대만 상장사의 최근 달 매출",
        (),
        partial(_twse, twse.TwseClient.monthly_revenues),
    ),
    Collection(
        # 공시마다 붙는 번호가 없고 한 회사가 같은 시각에 여럿을 낼 수 있어, 시각을 묶음으로 바꾼다.
        Dataset(
            "twse_announcement",
            twse.SERVICE,
            ("公司代號", "發言日期", "發言時間"),
            unique=False,
        ),
        "대만 상장사의 최근 하루 중대 공시",
        (),
        partial(_twse, twse.TwseClient.announcements),
    ),
)


# 세계은행


def _worldbank_data(**given: Any) -> list[Piece]:
    return [*worldbank_data(**given).pieces]


#: 코드가 같은 지표가 여러 출처에 있고, 출처까지 같으면서 내용이 다른 것도 있다.
_WORLDBANK_INDICATOR = Dataset(
    "worldbank_indicator", worldbank.SERVICE, ("id", worldbank.SOURCE_COLUMN), unique=False
)


def _worldbank_indicator(source: int | None = None, max_rows: int | None = None) -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, _key: str) -> _Rows:
        client = worldbank.WorldBankClient(transport=send, limiter=limiter)
        rows = client.indicators(source=source, max_rows=max_rows)
        return _filled((worldbank.SOURCE_COLUMN,), rows)

    return [Piece({"source": source, "max_rows": max_rows}, fetch)]


def _worldbank_country() -> list[Piece]:
    def fetch(send: Sender, limiter: RateLimiter, _key: str) -> _Rows:
        return worldbank.WorldBankClient(transport=send, limiter=limiter).countries()

    return [Piece({}, fetch)]


_WORLDBANK = (
    Collection(
        WORLDBANK_DATA,
        "나라별 지표 값",
        (
            Condition(
                "indicators",
                "지표 코드(worldbank_indicator에서 찾음)",
                ("SP.POP.TOTL",),
                required=True,
                many=True,
            ),
            Condition("countries", "나라 코드. 없으면 모든 나라", ("KOR", "USA"), many=True),
            Condition("date", "기간(2024, 2015:2024, 2024M01, 2024Q1)", "2015:2024"),
            Condition("mrv", "최근 시점의 수. date 대신 준다", 5, number=True),
            Condition("mrnev", "값이 있는 최근 시점의 수. date 대신 준다", 1, number=True),
            Condition("source", "출처 번호", 2, number=True),
        ),
        _worldbank_data,
    ),
    Collection(
        _WORLDBANK_INDICATOR,
        "지표 목록",
        (Condition("source", "출처 번호(2는 세계개발지표)", 2, number=True), _MAX_ROWS),
        _worldbank_indicator,
    ),
    Collection(
        Dataset("worldbank_country", worldbank.SERVICE, ("id",)),
        "나라와 지역 묶음 목록",
        (),
        _worldbank_country,
    ),
)

#: 데이터셋 이름으로 찾는 전체 목록.
CATALOG: Mapping[str, Collection] = {
    found.dataset.name: found
    for service in (
        _DATA_GO_KR,
        _ECOS,
        _EDINET,
        _FINLIFE,
        _FRED,
        _KOSIS,
        _KRX,
        _LAW,
        _OPENDART,
        _OPENDART_XBRL,
        _OPENFISCAL,
        _SEC,
        _SEC_XBRL,
        _TWSE,
        _WORLDBANK,
    )
    for found in service
}
