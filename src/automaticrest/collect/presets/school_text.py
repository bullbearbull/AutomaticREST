"""국가법령정보 프리셋 — 학칙·지방공사공단·공공기관 규정 본문 수집."""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    ascii_int,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    _DENIED,
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_ENV_VAR,
    SERVICE,
    _envelope_text,
    _error_page,
    _nested_envelope_text,
    _xml_envelope_text,
)

OUTPUT_TYPE = "JSON"
SOURCE = "법제처 국가법령정보센터"
TARGETS = ("school", "public", "pi")
PERSONAL_FIELDS = frozenset({"담당자명", "전화번호"})
RULE_FIELDS = (
    "행정규칙일련번호",
    "행정규칙명",
    "행정규칙종류",
    "행정규칙종류코드",
    "발령일자",
    "발령번호",
    "제개정구분명",
    "제개정구분코드",
    "조문형식여부",
    "행정규칙ID",
    "소관부처명",
    "소관부처코드",
    "담당부서기관코드",
    "담당부서기관명",
    "현행여부",
    "생성일자",
)
PART_FIELDS = frozenset(
    {
        "조문내용",
        "부칙공포일자",
        "부칙공포번호",
        "부칙내용",
        "별표키",
        "별표번호",
        "별표가지번호",
        "별표구분",
        "별표제목",
        "별표서식파일링크",
        "개정문내용",
        "제개정이유내용",
    }
)
_NAMED_FIELDS = frozenset(RULE_FIELDS) | PART_FIELDS | PERSONAL_FIELDS
_CONTAINER_FIELDS = frozenset({"조문", "부칙", "별표", "개정문", "제개정이유"})
_ADDENDUM_FIELDS = ("부칙공포일자", "부칙공포번호", "부칙내용")


class MissingSchoolRulesError(ApiError):
    """일부 규정을 찾지 못했지만 나머지는 저장했을 때의 오류."""

    def __init__(self, missing: Iterable[str]) -> None:
        """누락된 식별자를 값으로 들고 generic 오류를 만든다."""
        super().__init__(SERVICE, INVALID_RESPONSE, "일부 규정을 찾지 못했습니다.", status=HTTP_OK)
        self.missing = tuple(missing)


class SchoolRuleClient:
    """학교·공공기관 규정의 파트별 행 클라이언트."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC와 전송 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 보이지 않게 가린다."""
        return f"SchoolRuleClient(oc={MASK})"

    def text(
        self,
        target: str,
        *,
        rule_id: int | str | None = None,
        lid: int | str | None = None,
    ) -> list[dict[str, Any]]:
        """규정 하나의 본문 파트를 순서대로 돌려준다."""
        name = _check_target(target)
        if (rule_id is None) == (lid is None):
            raise ValueError("rule_id와 lid 중 하나만 지정해야 합니다.")
        param = "ID" if rule_id is not None else "LID"
        identifier = _identifier(rule_id if rule_id is not None else lid)
        query = urllib.parse.urlencode(
            {"OC": self._api_key.secret, "target": name, param: identifier, "type": OUTPUT_TYPE}
        )
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawService.do?{query}", self._timeout)
            payload = _payload(body, status)
            rows = _rows_for_payload(name, payload, status)
        return mask_secret_in_rows(rows, self._api_key.secret)


def collect_school_texts(
    out_dir: Path,
    target: str,
    ids: Iterable[int | str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """여러 규정의 본문을 `<target>_texts.csv`로 저장한다."""
    name = _check_target(target)
    if isinstance(ids, (str, bytes)):
        raise ValueError("규정 식별자 목록이어야 합니다.")
    numbers = list(dict.fromkeys(_identifier(value) for value in ids))
    if not numbers:
        raise ValueError("규정 식별자 목록이 비어 있습니다.")
    client = SchoolRuleClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for number in numbers:
        try:
            rows.extend(client.text(name, rule_id=number))
        except ApiError as exc:
            if exc.code == INVALID_RESPONSE or exc.status == 404:
                missing.append(number)
                continue
            raise
    path = write_rows_csv(rows, Path(out_dir) / f"{name}_texts.csv")
    if missing:
        raise MissingSchoolRulesError(missing)
    return path


def _check_target(target: str) -> str:
    token = target.strip() if isinstance(target, str) else ""
    if token not in TARGETS:
        raise ValueError("대상은 school, public, pi 중 하나여야 합니다.")
    return token


def _identifier(value: object) -> str:
    if isinstance(value, bool):
        raise ValueError("규정 식별자는 1 이상의 정수여야 합니다.")
    if isinstance(value, int):
        if value >= 1:
            return str(value)
    elif isinstance(value, str):
        token = value.strip()
        number = ascii_int(token)
        if number is not None and number >= 1:
            return token
    raise ValueError("규정 식별자는 1 이상의 정수여야 합니다.")


def _payload(body: bytes, status: int) -> Mapping[str, Any]:
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = None if payload is None else _envelope_text(payload)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        if _error_page(body):
            raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
        message = _xml_envelope_text(body)
        if message is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
        raise _invalid(status)
    message = _envelope_text(payload) or _nested_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _invalid(status: int = HTTP_OK) -> ApiError:
    return ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)


def _iter_objects(root: object) -> Iterator[Mapping[str, Any]]:
    pending: list[object] = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            yield node
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))


def _find_rule(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """규정 필드를 가장 많이 가진 객체를 규정 객체로 고른다."""
    candidates = [node for node in _iter_objects(payload) if set(RULE_FIELDS).intersection(node)]
    if not candidates:
        raise _invalid()
    return max(candidates, key=lambda node: sum(name in node for name in RULE_FIELDS))


def _find_values(root: object, key: str) -> list[object]:
    """이름이 같은 값을 문서 순서대로 모두 찾는다."""
    values: list[object] = []
    for node in _iter_objects(root):
        if key in node:
            values.append(node[key])
    return values


def _rows_for_payload(target: str, payload: Mapping[str, Any], status: int) -> list[dict[str, Any]]:
    """규정 객체와 본문 파트를 공통 칸을 가진 행으로 바꾼다."""
    if not any(_NAMED_FIELDS.intersection(node) for node in _iter_objects(payload)):
        raise _invalid(status)
    rule = _find_rule(payload)
    base: dict[str, Any] = {"대상": target}
    for name in RULE_FIELDS:
        base[name] = _cell(rule.get(name))
    for name, value in rule.items():
        if name in _CONTAINER_FIELDS and not _is_plain_text(value):
            continue
        if name not in _NAMED_FIELDS and name not in base:
            base[name] = _cell(value)

    parts: list[dict[str, Any]] = []
    for value in _find_values(payload, "조문내용"):
        parts.extend(_article_parts(value, status))
    parts.extend(_addendum_parts(payload, status))
    parts.extend(_table_parts(payload, status))
    parts.extend(_single_parts(payload, "개정문내용", "개정문", status))
    parts.extend(_single_parts(payload, "제개정이유내용", "제개정이유", status))
    if not parts:
        parts = [_part("본문 없음")]

    rows: list[dict[str, Any]] = []
    for sequence, part in enumerate(parts, 1):
        row = dict(base)
        row["순서"] = sequence
        row["구분"] = part["구분"]
        row["번호"] = part["번호"]
        row["가지번호"] = part["가지번호"]
        row["제목"] = part["제목"]
        row["내용"] = part["내용"]
        row["파일링크"] = part["파일링크"]
        for name, value in part["extra"].items():
            if name not in PERSONAL_FIELDS and name not in row:
                row[name] = _cell(value)
        row["출처"] = SOURCE
        rows.append(row)
    return rows


def _is_plain_text(value: object) -> bool:
    """묶음 이름의 칸에 객체가 아니라 글이나 글 목록이 왔는지 본다."""
    items = value if isinstance(value, list) else [value]
    return not _blank(value) and all(isinstance(item, str) for item in items)


def _part(
    kind: str,
    *,
    number: object = "",
    branch: object = "",
    title: object = "",
    content: object = "",
    link: object = "",
    extra: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    return {
        "구분": kind,
        "번호": _cell(number),
        "가지번호": _cell(branch),
        "제목": _cell(title),
        "내용": _cell(content),
        "파일링크": _cell(link),
        "extra": {} if extra is None else dict(extra),
    }


def _article_parts(value: object, status: int) -> list[dict[str, Any]]:
    """조문내용의 각 항목을 한 행으로 만든다."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return []
    if isinstance(value, str):
        return [_part("조문", content=value)]
    if not isinstance(value, list):
        raise _invalid(status)
    parts: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, str):
            if item.strip():
                parts.append(_part("조문", content=item))
        elif isinstance(item, list) and all(isinstance(text, str) for text in item):
            content = "\n".join(item)
            if content.strip():
                parts.append(_part("조문", content=content))
        else:
            raise _invalid(status)
    return parts


def _addendum_parts(payload: Mapping[str, Any], status: int) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for node in _iter_objects(payload):
        if not any(name in node for name in _ADDENDUM_FIELDS):
            continue
        for source in _split_columns(node, _ADDENDUM_FIELDS):
            data = {name: source.get(name) for name in _ADDENDUM_FIELDS}
            if all(_blank(value) for value in data.values()):
                continue
            content = _join_text(data["부칙내용"], status)
            parts.append(_part("부칙", content=content, extra=data))
    return parts


def _split_columns(source: Mapping[str, Any], names: tuple[str, ...]) -> list[Mapping[str, Any]]:
    """필드마다 나란한 목록을 같은 자리끼리 묶어 나눈다."""
    columns = [source[name] for name in names if name in source]
    if len(columns) < 2 or not all(isinstance(column, list) for column in columns):
        return [source]
    size = len(columns[0])
    if size == 0 or any(len(column) != size for column in columns):
        return [source]
    return [
        {**source, **{name: source[name][at] for name in names if name in source}}
        for at in range(size)
    ]


def _table_parts(payload: Mapping[str, Any], status: int) -> list[dict[str, Any]]:
    objects = _find_part_objects(payload, "별표")
    parts: list[dict[str, Any]] = []
    for item in objects:
        extra = {name: value for name, value in item.items() if name.startswith("별표")}
        if all(_blank(value) for value in extra.values()):
            continue
        parts.append(
            _part(
                "별표",
                number=item.get("별표번호"),
                branch=item.get("별표가지번호"),
                title=item.get("별표제목"),
                link=item.get("별표서식파일링크"),
                extra=extra,
            )
        )
    return parts


def _single_parts(
    payload: Mapping[str, Any], field: str, kind: str, status: int
) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for value in _find_values(payload, field):
        content = _join_text(value, status)
        if content.strip():
            parts.append(_part(kind, content=content))
    return parts


def _join_text(value: object, status: int) -> str:
    """하나의 파트에 있는 문자열 목록을 줄바꿈으로 잇는다."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        texts: list[str] = []
        for item in value:
            if isinstance(item, str):
                texts.append(item)
            elif isinstance(item, list) and all(isinstance(text, str) for text in item):
                texts.append("\n".join(item))
            else:
                raise _invalid(status)
        return "\n".join(texts)
    raise _invalid(status)


def _find_part_objects(root: object, prefix: str) -> list[Mapping[str, Any]]:
    """접두사 필드를 가진 가장 안쪽 객체를 찾는다."""
    if isinstance(root, Mapping):
        nested: list[Mapping[str, Any]] = []
        for value in root.values():
            nested.extend(_find_part_objects(value, prefix))
        if nested:
            return nested
        if any(
            isinstance(name, str)
            and name.startswith(prefix)
            and name not in (prefix, f"{prefix}단위")
            for name in root
        ):
            return [root]
        return []
    if isinstance(root, list):
        objects: list[Mapping[str, Any]] = []
        for item in root:
            objects.extend(_find_part_objects(item, prefix))
        return objects
    return []


def _blank(value: object) -> bool:
    """값이 비었는지 본다."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    if isinstance(value, list):
        return all(_blank(item) for item in value)
    if isinstance(value, Mapping):
        return all(_blank(item) for item in value.values())
    return False


def _cell(value: object) -> object:
    return "" if value is None else value
