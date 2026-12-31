"""공정거래위원회 결정문과 반복 정보를 법제처 API에서 받는다."""

import re
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    ApiError,
    RateLimiter,
    Transport,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    write_rows_csv,
)
from automaticrest.collect.presets.html_text import clean_value
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    SERVICE,
    LawClient,
    _envelope_text,
)

BASE_FIELDS = (
    "결정문일련번호",
    "문서유형",
    "사건번호",
    "사건명",
    "피심정보명",
    "피심정보내용",
    "별지",
    "결정요지",
)
RESOLUTION_FIELDS = (
    "회의종류",
    "결정번호",
    "결정일자",
    "원심결",
    "재산정심결",
    "후속심결",
    "심의정보명",
    "심의정보내용",
    "의결문",
    "주문",
    "신청취지",
    "이유",
    "의결일자",
    "위원정보",
    "각주번호",
    "각주내용",
)
RECOMMENDATION_FIELDS = (
    "의결서종류",
    "시정권고참조법률",
    "시정권고사항",
    "시정권고이유",
    "법위반내용",
    "적용법조",
    "법령의적용",
    "시정기한",
    "수락여부통지기간",
    "수락여부통지기한",
    "수락거부시의조치",
    "수락거부시조치방침",
)
FIELDS = BASE_FIELDS + RESOLUTION_FIELDS + RECOMMENDATION_FIELDS
SOURCE = "법제처 국가법령정보센터"
DETAIL_GROUPS = (
    ("피심정보", "피심정보명", "피심정보내용"),
    ("심의정보", "심의정보명", "심의정보내용"),
    ("각주", "각주번호", "각주내용"),
)


class FtcClient(LawClient):
    """공정거래위원회 결정문을 조회하고 같은 결정을 다시 가져오지 않는다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(oc, transport=transport, limiter=limiter, timeout=timeout)
        self._cache: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}

    def decision(self, item_id: str | int) -> dict[str, Any]:
        """결정문의 모든 안내 필드를 한 행으로 돌려준다."""
        row, _ = self._load(_number(item_id))
        return dict(row)

    def details(self, item_id: str | int) -> list[dict[str, Any]]:
        """피심정보·심의정보·각주를 행으로 돌려주며 위원정보와 위원 이름은 제외한다."""
        _, rows = self._load(_number(item_id))
        return [dict(row) for row in rows]

    def _load(self, number: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        key = number.lstrip("0") or "0"
        if key in self._cache:
            return self._cache[key]
        query = urllib.parse.urlencode(
            {"OC": self._api_key.secret, "target": "ftc", "ID": number, "type": "JSON"}
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            decision = next((item for item in objects if "결정문일련번호" in item), None)
            if decision is None:
                raise _invalid()
            merged = _merged(decision, objects)
            if not _same_number(merged.get("결정문일련번호"), number):
                raise _invalid()
            row = _decision_row(merged)
            details = _detail_rows(objects, str(row["결정문일련번호"]))
            row = mask_secret_in_rows([row], self._api_key.secret)[0]
            details = mask_secret_in_rows(details, self._api_key.secret)
        self._cache[key] = (row, details)
        return row, details


def collect_ftc(
    out_dir: Path,
    ids: Iterable[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> tuple[Path, Path]:
    """결정문과 반복 정보를 각각 ftc_decisions.csv와 ftc_details.csv로 저장한다."""
    if isinstance(ids, (str, bytes)):
        raise ValueError("일련번호 목록이어야 합니다.")
    items = list(ids)
    if not items:
        raise ValueError("일련번호 목록이 비어 있습니다.")
    numbers = list(dict.fromkeys((_number(item).lstrip("0") or "0") for item in items))
    client = FtcClient(oc, transport=transport, limiter=limiter)
    decisions: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    for number in numbers:
        row, detail_rows = client._load(number)
        decisions.append(row)
        details.extend(detail_rows)
    return (
        write_rows_csv(decisions, Path(out_dir) / "ftc_decisions.csv"),
        write_rows_csv(details, Path(out_dir) / "ftc_details.csv"),
    )


def _number(value: object) -> str:
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if re.fullmatch(r"[0-9]+", token, re.ASCII) is None:
        raise ValueError("일련번호가 올바르지 않습니다.")
    return token


def _same_number(value: object, expected: str) -> bool:
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if re.fullmatch(r"[0-9]+", token, re.ASCII) is None:
        return False
    return (token.lstrip("0") or "0") == (expected.lstrip("0") or "0")


def _dicts(value: object) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            objects.append(node)
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return objects


def _error_text(payload: dict[str, Any]) -> str | None:
    """최상위 또는 중첩 Response 객체에 담긴 오류 문구를 꺼낸다."""
    text = _envelope_text(payload)
    if text is not None:
        return text
    nested = payload.get("Response")
    return _envelope_text(nested) if isinstance(nested, dict) else None


def _payload(body: bytes, status: int) -> dict[str, Any]:
    payload = decode_json_object(body)
    if status != 200:
        message = None if payload is None else _error_text(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        raise _invalid()
    message = _error_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _invalid() -> ApiError:
    return ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)


def _merged(decision: dict[str, Any], objects: list[dict[str, Any]]) -> dict[str, Any]:
    """여러 객체에 나뉜 필드를 모은다. 값이 서로 다르면 모두 목록으로 남긴다."""
    merged = dict(decision)
    for name in FIELDS:
        found = [item[name] for item in objects if item.get(name) is not None]
        if found:
            merged[name] = found[0] if all(value == found[0] for value in found) else found
    return merged


def _decision_row(decision: dict[str, Any]) -> dict[str, Any]:
    row = {
        name: clean_value(decision.get(name) if decision.get(name) is not None else "")
        for name in FIELDS
    }
    for name, value in decision.items():
        if name not in row:
            row[name] = clean_value(value if value is not None else "")
    row["출처"] = SOURCE
    return row


def _detail_rows(objects: list[dict[str, Any]], decision_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for group, name_field, text_field in DETAIL_GROUPS:
        pairs = _pairs(objects, group, name_field, text_field)
        for order, (name, text) in enumerate(pairs, 1):
            rows.append(
                {
                    "결정문일련번호": decision_id,
                    "순서": order,
                    "구분": group,
                    "이름": clean_value(name if name is not None else ""),
                    "내용": clean_value(text if text is not None else ""),
                    "출처": SOURCE,
                }
            )
    return rows


def _pairs(
    objects: list[dict[str, Any]], group: str, name_field: str, text_field: str
) -> list[tuple[object, object]]:
    pairs: list[tuple[object, object]] = []
    for item in objects:
        name, text = item.get(name_field), item.get(text_field)
        if isinstance(name, list) or isinstance(text, list):
            names, texts = _items(name), _items(text)
            if len(names) != len(texts):
                raise _invalid()
            pairs.extend(zip(names, texts, strict=True))
        elif name is not None or text is not None:
            pairs.append((name, text))
    if not pairs and any(item.get(group) not in (None, "", [], {}) for item in objects):
        raise _invalid()
    return pairs


def _items(value: object) -> list[object]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]
