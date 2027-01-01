"""법령해석례와 행정심판례 본문을 법제처 API에서 받는다."""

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

FIELDS = {
    "expc": (
        "법령해석례일련번호",
        "안건명",
        "안건번호",
        "해석일자",
        "해석기관코드",
        "해석기관명",
        "질의기관코드",
        "질의기관명",
        "관리기관코드",
        "등록일시",
        "질의요지",
        "회답",
        "이유",
    ),
    "decc": (
        "행정심판례일련번호",
        "사건명",
        "사건번호",
        "처분일자",
        "의결일자",
        "처분청",
        "재결청",
        "재결례유형명",
        "재결례유형코드",
        "주문",
        "청구취지",
        "이유",
        "재결요지",
    ),
}
SOURCE = "법제처 국가법령정보센터"


class LawOpinionClient(LawClient):
    """법령해석례와 행정심판례 본문을 한 행으로 돌려준다."""

    def text(self, target: str, item_id: str | int) -> dict[str, Any]:
        """대상과 일련번호를 검증하고 결정 본문을 가져온다."""
        if target not in FIELDS:
            raise ValueError("대상은 expc 또는 decc여야 합니다.")
        number = _number(item_id)
        fields = FIELDS[target]
        query = urllib.parse.urlencode(
            {"OC": self._api_key.secret, "target": target, "ID": number, "type": "JSON"}
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            decision = next((item for item in objects if set(fields).intersection(item)), None)
            if decision is None or not _same_number(decision.get(fields[0]), number):
                raise _invalid()
            row = _row(decision, fields, target)
        return mask_secret_in_rows([row], self._api_key.secret)[0]


def collect_law_opinions(
    out_dir: Path,
    target: str,
    ids: Iterable[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """선택한 대상의 본문을 대상별 CSV 파일로 저장한다."""
    if target not in FIELDS:
        raise ValueError("대상은 expc 또는 decc여야 합니다.")
    if isinstance(ids, (str, bytes)):
        raise ValueError("일련번호 목록이어야 합니다.")
    items = list(ids)
    if not items:
        raise ValueError("일련번호 목록이 비어 있습니다.")
    numbers = list(dict.fromkeys((_number(item).lstrip("0") or "0") for item in items))
    client = LawOpinionClient(oc, transport=transport, limiter=limiter)
    rows = [client.text(target, number) for number in numbers]
    return write_rows_csv(rows, Path(out_dir) / f"{target}_texts.csv")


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


def _row(decision: dict[str, Any], fields: tuple[str, ...], target: str) -> dict[str, Any]:
    row = {
        name: clean_value(decision.get(name) if decision.get(name) is not None else "")
        for name in fields
    }
    main = ("회답",) if target == "expc" else ("주문", "이유")
    row["본문상태"] = "있음" if any(_has_text(row.get(name)) for name in main) else "없음"
    for name, value in decision.items():
        if name not in row:
            row[name] = clean_value(value if value is not None else "")
    row["출처"] = SOURCE
    return row


def _has_text(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_has_text(item) for item in value)
    return False
