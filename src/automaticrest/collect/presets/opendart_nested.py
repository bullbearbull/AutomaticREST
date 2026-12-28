"""OpenDART 묶음 응답 프리셋 — 증권신고서(DS006)와 보수 보고서 Ver 2.0을 평평한 행으로 꺼낸다."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from automaticrest.collect.client import mask_secret_in_rows
from automaticrest.collect.presets.opendart import (
    _STATUS_KEYS,
    REPORT_CODES,
    STATUS_NO_DATA,
    OpenDartClient,
    _text,
)


@dataclass(frozen=True)
class RegistrationGroup:
    """증권신고서 응답의 그룹 하나 — 가이드의 그룹 제목과 그 그룹이 놓일 데이터셋 이름."""

    title: str
    dataset: str


@dataclass(frozen=True)
class RegistrationApi:
    """증권신고서 API 하나 — 부를 주소 이름, 데이터셋 설명에 쓸 이름, 그룹 목록."""

    endpoint: str
    label: str
    groups: tuple[RegistrationGroup, ...]


@dataclass(frozen=True)
class PayApi:
    """보수 보고서 API 하나 — 부를 주소 이름, 데이터셋 이름, 데이터셋 설명에 쓸 이름."""

    endpoint: str
    dataset: str
    label: str


def _groups(prefix: str, groups: tuple[tuple[str, str], ...]) -> tuple[RegistrationGroup, ...]:
    """그룹 제목과 데이터셋 이름의 뒷부분으로 그룹 표를 만든다."""
    return tuple(RegistrationGroup(title, f"{prefix}_{slug}") for title, slug in groups)


#: 증권신고서(DS006) API 여섯. 가이드의 그룹 제목마다 데이터셋 하나가 된다.
REGISTRATION_APIS: dict[str, RegistrationApi] = {
    "estkRs": RegistrationApi(
        "estkRs.json",
        "지분증권",
        _groups(
            "opendart_registration_equity",
            (
                ("일반사항", "general"),
                ("증권의종류", "security_types"),
                ("인수인정보", "underwriters"),
                ("자금의사용목적", "proceeds"),
                ("매출인에관한사항", "sellers"),
                ("일반청약자환매청구권", "put_right"),
            ),
        ),
    ),
    "bdRs": RegistrationApi(
        "bdRs.json",
        "채무증권",
        _groups(
            "opendart_registration_debt",
            (
                ("일반사항", "general"),
                ("인수인정보", "underwriters"),
                ("자금의사용목적", "proceeds"),
                ("매출인에관한사항", "sellers"),
            ),
        ),
    ),
    "stkdpRs": RegistrationApi(
        "stkdpRs.json",
        "증권예탁증권",
        _groups(
            "opendart_registration_depositary",
            (
                ("일반사항", "general"),
                ("증권의종류", "security_types"),
                ("인수인정보", "underwriters"),
                ("자금의사용목적", "proceeds"),
                ("매출인에관한사항", "sellers"),
            ),
        ),
    ),
    "mgRs": RegistrationApi(
        "mgRs.json",
        "합병",
        _groups(
            "opendart_registration_merger",
            (
                ("일반사항", "general"),
                ("발행증권", "issued_securities"),
                ("당사회사에관한사항", "parties"),
            ),
        ),
    ),
    "extrRs": RegistrationApi(
        "extrRs.json",
        "주식의포괄적교환·이전",
        _groups(
            "opendart_registration_exchange",
            (
                ("일반사항", "general"),
                ("발행증권", "issued_securities"),
                ("당사회사에관한사항", "parties"),
            ),
        ),
    ),
    "dvRs": RegistrationApi(
        "dvRs.json",
        "분할",
        _groups(
            "opendart_registration_split",
            (
                ("일반사항", "general"),
                ("발행증권", "issued_securities"),
                ("당사회사에관한사항", "parties"),
            ),
        ),
    ),
}

#: 보수 보고서 Ver 2.0 API 둘. 응답의 `group`은 사람 하나하나이고 그 안의 `list`가 겹친 목록이다.
PAY_APIS: dict[str, PayApi] = {
    "hmvAuditIndvdlBySttusV2": PayApi(
        "hmvAuditIndvdlBySttusV2.json",
        "opendart_officer_pay_v2",
        "이사·감사의 개인별 보수현황(5억원 이상)",
    ),
    "indvdlByPayV2": PayApi(
        "indvdlByPayV2.json",
        "opendart_top_pay_v2",
        "개인별 보수지급 금액(5억 이상 상위 5인)",
    ),
}


class OpenDartNestedClient(OpenDartClient):
    """그룹이나 겹친 목록이 든 OpenDART 응답을 평평한 행으로 꺼낸다.

    상태 코드 확인과 키 가리기는 `OpenDartClient`의 것을 그대로 쓴다.
    """

    def registration(
        self, endpoint: str, corp_code: str, bgn_de: str, end_de: str
    ) -> list[dict[str, Any]]:
        """증권신고서 한 API의 응답을 그룹 제목을 붙인 행 목록으로 꺼낸다.

        `endpoint`는 `REGISTRATION_APIS`의 키다. 데이터가 없으면(013) 빈 목록이다.
        """
        api = _registration_api(endpoint)
        payload = self._call(
            api.endpoint,
            {"corp_code": _text(corp_code), "bgn_de": _text(bgn_de), "end_de": _text(end_de)},
        )
        if _text(payload.get("status")) == STATUS_NO_DATA:
            return []
        rows = [{**item, "title": title} for title, item in _group_items(payload)]
        return mask_secret_in_rows(rows, self._api_key.secret)

    def registration_group(
        self, endpoint: str, title: str, corp_code: str, bgn_de: str, end_de: str
    ) -> list[dict[str, Any]]:
        """증권신고서 응답에서 그룹 제목이 `title`인 행만 꺼낸다. 그런 그룹이 없으면 빈 목록이다."""
        rows = self.registration(endpoint, corp_code, bgn_de, end_de)
        return [row for row in rows if row["title"] == _text(title)]

    def pay(
        self, endpoint: str, corp_code: str, bsns_year: str, reprt_code: str
    ) -> list[dict[str, Any]]:
        """보수 보고서 한 API의 응답을 사람마다 한 행씩 꺼낸다.

        사람마다 딸린 `list`가 여럿이면 그 수만큼 사람을 되풀이한다. `list`가 없거나
        비었으면 사람 한 행을 두고 딸린 칸을 비워 둔다. 데이터가 없으면(013) 빈 목록이다.
        """
        api = _pay_api(endpoint)
        if reprt_code not in REPORT_CODES:
            raise ValueError(f"보고서 코드는 {', '.join(REPORT_CODES)} 중 하나여야 합니다.")
        payload = self._call(
            api.endpoint,
            {
                "corp_code": _text(corp_code),
                "bsns_year": _text(bsns_year),
                "reprt_code": reprt_code,
            },
        )
        if _text(payload.get("status")) == STATUS_NO_DATA:
            return []
        head = {
            name: value
            for name, value in payload.items()
            if name not in _STATUS_KEYS and name != "group"
        }
        rows: list[dict[str, Any]] = []
        for person in _objects(payload.get("group")):
            fields = {name: value for name, value in person.items() if name != "list"}
            for entry in _objects(person.get("list")) or [{}]:
                rows.append({**head, **fields, **entry})
        return mask_secret_in_rows(rows, self._api_key.secret)


def _registration_api(endpoint: str) -> RegistrationApi:
    """증권신고서 API 이름을 표에서 찾는다. 모르는 이름이면 `ValueError`."""
    api = REGISTRATION_APIS.get(endpoint) if isinstance(endpoint, str) else None
    if api is None:
        names = ", ".join(REGISTRATION_APIS)
        raise ValueError(f"증권신고서 API 이름은 {names} 가운데 하나여야 합니다.")
    return api


def _pay_api(endpoint: str) -> PayApi:
    """보수 보고서 API 이름을 표에서 찾는다. 모르는 이름이면 `ValueError`."""
    api = PAY_APIS.get(endpoint) if isinstance(endpoint, str) else None
    if api is None:
        names = ", ".join(PAY_APIS)
        raise ValueError(f"보수 보고서 API 이름은 {names} 가운데 하나여야 합니다.")
    return api


def _group_items(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """응답의 `group`을 (그룹 제목, 행) 짝의 목록으로 꺼낸다.

    `group`과 그 안의 `list`는 목록이지만 객체 하나만 와도 받는다. 없는 쪽은 빈 목록이다.
    """
    pairs: list[tuple[str, dict[str, Any]]] = []
    for group in _objects(payload.get("group")):
        title = _text(group.get("title"))
        for item in _objects(group.get("list")):
            pairs.append((title, item))
    return pairs


def _objects(value: Any) -> list[dict[str, Any]]:
    """목록이면 안의 객체만, 객체 하나면 그것만 꺼낸다. 다른 값이면 빈 목록이다."""
    if isinstance(value, dict):
        return [dict(value)] if value else []
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict) and item]
