"""법률·시행령·시행규칙의 3단 비교 조문을 수집한다."""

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
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    SERVICE,
    LawClient,
    _envelope_text,
    _nested_envelope_text,
    _xml_envelope_text,
)

BASIC_FIELDS = (
    "법령ID",
    "법령일련번호",
    "공포일자",
    "공포번호",
    "법종구분",
    "법령명",
    "시행일자",
    "제개정구분",
    "삼단비교존재여부",
)
ARTICLE_FIELDS = ("조번호", "조가지번호", "조제목", "조내용")
COLUMNS = (
    "법령ID",
    "법령일련번호",
    "법령명",
    "시행일자",
    "순서",
    "법률조번호",
    "법률조가지번호",
    "법률조제목",
    "법률조내용",
    "하위구분",
    "하위법령명",
    "하위조번호",
    "하위조가지번호",
    "하위조제목",
    "하위조내용",
    "상위시행령조번호",
    "상위시행령조가지번호",
)
SOURCE = "법제처 국가법령정보센터"


class LawThreeClient(LawClient):
    """3단 비교에서 법률 조문과 하위 조문의 연결을 조회한다."""

    def links(self, law_id: str) -> list[dict[str, Any]]:
        """위임조문 삼단비교를 평탄화한 행 목록을 돌려준다."""
        if not isinstance(law_id, str) or re.fullmatch(r"[0-9]{6}", law_id, re.ASCII) is None:
            raise ValueError("법령ID는 여섯 자리 숫자여야 합니다.")
        query = urllib.parse.urlencode(
            {
                "OC": self._api_key.secret,
                "target": "thdCmp",
                "ID": law_id,
                "knd": "2",
                "type": "JSON",
            }
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            basic = next((item for item in objects if "법령ID" in item and "법령명" in item), None)
            if basic is None:
                raise _invalid()
            if basic.get("삼단비교존재여부") == "N":
                rows: list[dict[str, Any]] = []
            else:
                comparison = next((item for item in objects if "법률조문" in item), None)
                if comparison is None:
                    raise _invalid()
                rows = _rows(basic, _items(comparison.get("법률조문")))
            rows = mask_secret_in_rows(rows, self._api_key.secret)
        return rows


def collect_law_three(
    out_dir: Path,
    law_ids: Iterable[str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """3단 비교 행을 law_three.csv로 저장한다."""
    if isinstance(law_ids, (str, bytes)):
        raise ValueError("법령ID 목록이어야 합니다.")
    items = list(law_ids)
    if not items:
        raise ValueError("법령ID 목록이 비어 있습니다.")
    for item in items:
        if not isinstance(item, str) or re.fullmatch(r"[0-9]{6}", item, re.ASCII) is None:
            raise ValueError("법령ID는 여섯 자리 숫자여야 합니다.")
    client = LawThreeClient(oc, transport=transport, limiter=limiter)
    rows = [row for law_id in dict.fromkeys(items) for row in client.links(law_id)]
    return write_rows_csv(rows, Path(out_dir) / "law_three.csv")


def _items(value: object) -> list[object]:
    # 아래 조문이 없으면 칸이 없거나 빈 글자로 온다.
    if value in (None, "", {}):
        return []
    return value if isinstance(value, list) else [value]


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


def _payload(body: bytes, status: int) -> dict[str, Any]:
    payload = decode_json_object(body)
    if status != 200:
        message = (
            _xml_envelope_text(body)
            if payload is None
            else _envelope_text(payload) or _nested_envelope_text(payload)
        )
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        message = _xml_envelope_text(body)
        if message is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
        raise _invalid()
    message = _envelope_text(payload) or _nested_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _invalid() -> ApiError:
    return ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)


def _article(value: object, below: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict) or not any(name in value for name in ARTICLE_FIELDS):
        raise _invalid()
    _check_below(value, below)
    return value


def _check_below(value: dict[str, Any], below: tuple[str, ...]) -> None:
    """아는 자리가 아닌 곳에 조문이 있으면 빠뜨리지 않고 오류로 낸다."""
    for name, inner in value.items():
        if name not in below and any(set(ARTICLE_FIELDS) & item.keys() for item in _dicts(inner)):
            raise _invalid()


def _rules(container: object) -> list[dict[str, Any]]:
    if container in (None, "", {}):
        return []
    if isinstance(container, dict):
        if "시행규칙조문" not in container:
            raise _invalid()
        _check_below(container, ("시행규칙조문",))
        container = container["시행규칙조문"]
    elif not isinstance(container, list):
        raise _invalid()
    return [_article(item) for item in _items(container)]


def _rows(basic: dict[str, Any], values: list[object]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # 한 시행령 조문에 시행규칙이 여럿이면 이어지는 행은 시행령조문의 법령명을 빈 글자로 보낸다.
    last_decree: tuple[tuple[object, object], tuple[object, object], str] | None = None
    for value in values:
        law = _article(value, ("시행령조문", "시행규칙조문목록", "시행규칙조문"))
        article = (law.get("조번호"), law.get("조가지번호"))
        decrees: list[dict[str, Any]] = []
        for item in _items(law.get("시행령조문")):
            decree = _article(item, ("시행규칙조문목록",))
            number = (decree.get("조번호"), decree.get("조가지번호"))
            name = decree.get("하위법령명") or decree.get("법령명") or ""
            if not name and last_decree is not None and last_decree[:2] == (article, number):
                name = last_decree[2]
                decree = {**decree, "법령명": name}
            if name:
                last_decree = (article, number, name)
            decrees.append(decree)
        # 시행규칙 조문은 목록에 싸여 오기도 하고 법률 조문에 바로 붙어 오기도 한다.
        direct_rules = [
            *_rules(law.get("시행규칙조문목록")),
            *(_article(item) for item in _items(law.get("시행규칙조문"))),
        ]
        emitted = False
        for decree in decrees:
            rows.append(_row(basic, law, "시행령", decree))
            emitted = True
            for rule in _rules(decree.get("시행규칙조문목록")):
                rows.append(_row(basic, law, "시행규칙", rule, decree))
                emitted = True
        for rule in direct_rules:
            rows.append(_row(basic, law, "시행규칙", rule))
            emitted = True
        if not emitted:
            rows.append(_row(basic, law, "", None))
    for order, row in enumerate(rows, 1):
        row["순서"] = order
        row["출처"] = SOURCE
    return rows


def _row(
    basic: dict[str, Any],
    law: dict[str, Any],
    kind: str,
    lower: dict[str, Any] | None,
    parent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = dict.fromkeys(COLUMNS, "")
    for name in ("법령ID", "법령일련번호", "법령명", "시행일자"):
        row[name] = _cell(basic.get(name))
    for name in ARTICLE_FIELDS:
        row[f"법률{name}"] = _cell(law.get(name))
    row["하위구분"] = kind
    if lower is not None:
        row["하위법령명"] = _cell(lower.get("하위법령명") or lower.get("법령명", ""))
        for name in ARTICLE_FIELDS:
            row[f"하위{name}"] = _cell(lower.get(name))
    if parent is not None:
        row["상위시행령조번호"] = _cell(parent.get("조번호"))
        row["상위시행령조가지번호"] = _cell(parent.get("조가지번호"))
    return row


def _cell(value: object) -> object:
    return "" if value is None else value
