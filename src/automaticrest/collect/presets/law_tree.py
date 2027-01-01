"""국가법령정보 법령 체계도 수집 프리셋.

받은 자료를 쓸 때는 출처를 표시한다. 요청을 보내는 IP나 도메인을 등록해야 한다.
"""

from __future__ import annotations

import urllib.parse
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    decode_json,
    mask_secret_in_rows,
    masked_errors,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_PARAM,
    OUTPUT_TYPE,
    SERVICE,
    _envelope_text,
)
from automaticrest.collect.presets.law_go_kr import KEY_ENV_VAR as LAW_KEY_ENV_VAR

TREE_PATH = "/lawService.do"
TARGET = "lsStmd"
MST_PARAM = "MST"
TYPE_PARAM = "type"
SOURCE = "법제처 국가법령정보센터"
KEY_ENV_VAR = LAW_KEY_ENV_VAR
MAX_DEPTH = 20

#: 기본정보에 나오는 필드. 바깥 키 이름에 의존하지 않는다.
BASIC_FIELDS = (
    "법령ID",
    "법령일련번호",
    "공포일자",
    "공포번호",
    "법종구분",
    "법령명",
    "시행일자",
    "제개정구분",
    "본문상세링크",
)
CHILDREN_FIELD = "상하위법"
BASIC_FIELD = "기본정보"
#: 위아래 관계가 아닌 법령이 드는 칸. 아래 법령으로 잇지 않고 값을 그대로 둔다.
RELATED_FIELD = "관련법령"
#: 조례와 고시에만 있는 칸. 법령 칸 없이 이것만 있으면 아래 법령이 아니다.
OTHER_KIND_FIELDS = ("자치법규명", "자치법규일련번호", "행정규칙명", "행정규칙일련번호")
RESERVED_FIELDS = frozenset(
    {
        "기준_법령일련번호",
        "순서",
        "단계",
        "상위_법령일련번호",
        "구분",
        "출처",
        BASIC_FIELD,
        CHILDREN_FIELD,
    }
)


class TreeClient:
    """국가법령정보 법령 체계도 API를 표준 라이브러리만으로 호출한다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_LAW_OC` 환경 변수를 읽는다.
    `transport`와 `limiter`는 테스트가 가짜 구현으로 바꿔 끼울 수 있다.
    """

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC와 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 모두 가린다."""
        return f"TreeClient(oc={MASK})"

    def tree(self, mst: str | int) -> list[dict[str, Any]]:
        """체계도의 법령을 부모가 자식보다 먼저 오는 행 목록으로 돌려준다."""
        law_id = _check_mst(mst)
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(self._url(law_id), self._timeout)
            rows = _rows_from_body(body, status, law_id)
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _url(self, mst: str) -> str:
        """법령 체계도 조회 주소를 만든다."""
        query = {
            KEY_PARAM: self._api_key.secret,
            "target": TARGET,
            MST_PARAM: mst,
            TYPE_PARAM: OUTPUT_TYPE,
        }
        return f"{BASE_URL}{TREE_PATH}?{urllib.parse.urlencode(query)}"


def collect_law_tree(
    out_dir: Path,
    msts: Sequence[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """여러 기준 법령의 체계도를 `law_tree.csv`로 저장한다."""
    law_ids = _check_msts(msts)
    client = TreeClient(oc, transport=transport, limiter=limiter)
    rows = [row for law_id in law_ids for row in client.tree(law_id)]
    return write_rows_csv(rows, Path(out_dir) / "law_tree.csv")


def _check_mst(mst: str | int) -> str:
    """양의 ASCII 정수인지 확인하고 같은 번호를 한 형태로 맞춘다."""
    if isinstance(mst, bool):
        raise ValueError("MST는 양의 정수여야 합니다.")
    if isinstance(mst, int):
        if mst <= 0:
            raise ValueError("MST는 양의 정수여야 합니다.")
        return str(mst)
    if not isinstance(mst, str):
        raise ValueError("MST는 양의 정수여야 합니다.")
    token = mst.strip()
    if not token or not token.isascii() or not token.isdigit() or not token.strip("0"):
        raise ValueError("MST는 양의 정수여야 합니다.")
    return token.lstrip("0")


def _check_msts(msts: Sequence[str | int]) -> list[str]:
    """번호 목록을 모두 검증하고 중복을 제거한다."""
    if isinstance(msts, (str, bytes)) or not isinstance(msts, Sequence):
        raise ValueError("MSTs는 비어 있지 않은 번호 목록이어야 합니다.")
    checked = [_check_mst(mst) for mst in msts]
    if not checked:
        raise ValueError("MSTs는 비어 있지 않은 번호 목록이어야 합니다.")
    return list(dict.fromkeys(checked))


def _error_text(mapping: Mapping[str, Any] | None) -> str | None:
    """바깥 객체 또는 `Response` 안쪽 객체의 오류 문구를 꺼낸다."""
    if mapping is None:
        return None
    text = _envelope_text(mapping)
    if text is not None:
        return text
    nested = mapping.get("Response")
    return _envelope_text(nested) if isinstance(nested, Mapping) else None


def _rows_from_body(body: bytes, status: int, mst: str) -> list[dict[str, Any]]:
    """응답에서 필드 이름으로 루트 법령을 찾아 체계도 행을 만든다."""
    payload = decode_json(body)
    mapping = payload if isinstance(payload, Mapping) else None
    if status != HTTP_OK:
        detail = _error_text(mapping) or _UNREADABLE_RESPONSE
        raise ApiError(SERVICE, str(status), detail, status=status)
    if payload is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    envelope = _error_text(mapping)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    root = _find_law(payload)
    if root is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 법령 필드가 없습니다.", status=status)

    rows: list[dict[str, Any]] = []

    def visit(law: Mapping[str, Any], depth: int, parent_id: Any, group: str) -> None:
        if depth > MAX_DEPTH:
            raise ApiError(
                SERVICE,
                INVALID_RESPONSE,
                "법령 체계도가 허용 깊이를 넘었습니다.",
                status=status,
            )
        basic = _basic_info(law)
        children, branch_fields = _child_branches(law)
        row: dict[str, Any] = {
            "기준_법령일련번호": mst,
            "순서": len(rows) + 1,
            "단계": depth,
            "상위_법령일련번호": _value(parent_id),
            "구분": group or _value(basic.get("법종구분")),
        }
        for field in BASIC_FIELDS:
            row[field] = _value(basic.get(field))
        for field, value in basic.items():
            if field in branch_fields or field in BASIC_FIELDS or field in RESERVED_FIELDS:
                continue
            row[field] = _value(value)
        for field, value in law.items():
            if field in branch_fields or field in BASIC_FIELDS or field in RESERVED_FIELDS:
                continue
            row[field] = _value(value)
        row["출처"] = SOURCE
        rows.append(row)
        for child_group, child in children:
            visit(child, depth + 1, basic.get("법령일련번호"), child_group)

    visit(root, 1, "", "")
    return rows


def _child_branches(
    law: Mapping[str, Any],
) -> tuple[list[tuple[str, dict[str, Any]]], frozenset[str]]:
    """법령 객체에서 하위 법령이 든 갈래와 그 필드 이름을 꺼낸다.

    아래 법령은 `상하위법` 아래에만 있지 않고 법령 객체 자신의 `시행령`·`시행규칙` 같은
    필드에 붙어 오기도 한다. 키 이름에 기대지 않고 법령 객체가 든 필드를 모두 잇는다.
    """
    children: list[tuple[str, dict[str, Any]]] = []
    branch_fields: set[str] = set()
    inside = law.get(CHILDREN_FIELD)
    if inside is not None:
        children.extend(_iter_children(inside))
    for field, value in law.items():
        if field in RESERVED_FIELDS or field in BASIC_FIELDS or field == RELATED_FIELD:
            continue
        found = _iter_children(value)
        if not found:
            continue
        branch_fields.add(field)
        children.extend((child_group or str(field), child) for child_group, child in found)
    return children, frozenset(branch_fields)


def _find_law(payload: object) -> dict[str, Any] | None:
    """중첩 구조에서 기본정보 필드를 가진 첫 법령 객체를 찾는다."""
    pending: deque[object] = deque([payload])
    while pending:
        node = pending.popleft()
        if isinstance(node, Mapping):
            if _has_basic_info(node):
                return {str(key): value for key, value in node.items()}
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return None


def _basic_object(value: object) -> Mapping[str, Any] | None:
    """기본정보 객체를 꺼내며, 한 항목 목록으로 와도 같은 객체로 본다."""
    if isinstance(value, Mapping):
        return value
    if isinstance(value, list):
        for item in value:
            if isinstance(item, Mapping) and any(field in item for field in BASIC_FIELDS):
                return item
    return None


def _basic_info(law: Mapping[str, Any]) -> dict[str, Any]:
    """법령 객체 안에서 기본정보 필드를 가진 객체를 찾는다."""
    direct = _basic_object(law.get(BASIC_FIELD))
    if direct is not None and any(field in direct for field in BASIC_FIELDS):
        basic = {str(key): value for key, value in direct.items()}
        # 기본정보에 일부만 있으면 법령 객체에 바로 적힌 값으로 채운다.
        for field in BASIC_FIELDS:
            if field in law and basic.get(field) in (None, ""):
                basic[field] = law[field]
        return basic
    if any(field in law for field in BASIC_FIELDS):
        return {str(key): value for key, value in law.items()}
    pending: deque[object] = deque(law.values())
    while pending:
        node = pending.popleft()
        if isinstance(node, Mapping):
            if any(field in node for field in BASIC_FIELDS):
                return {str(key): value for key, value in node.items()}
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {}


def _iter_children(value: object) -> list[tuple[str, dict[str, Any]]]:
    """상하위법 값에서 그룹 이름과 법령 객체를 들어온 순서대로 꺼낸다."""
    found: list[tuple[str, dict[str, Any]]] = []
    pending: list[tuple[str, object]] = [("", value)]
    while pending:
        group, node = pending.pop()
        if isinstance(node, Mapping):
            law = _as_law(node)
            if law is not None:
                found.append((group, law))
                continue
            for key, child in reversed(list(node.items())):
                child_group = group if key in (BASIC_FIELD, CHILDREN_FIELD) else str(key)
                pending.append((child_group, child))
        elif isinstance(node, list):
            pending.extend((group, child) for child in reversed(node))
    return found


def _as_law(node: Mapping[str, Any]) -> dict[str, Any] | None:
    """기본정보 필드가 있으면 법령 객체로 돌려준다."""
    if not _has_basic_info(node):
        return None
    direct = _basic_object(node.get(BASIC_FIELD))
    info = direct if direct is not None else node
    if any(field in info for field in OTHER_KIND_FIELDS) and not any(
        field in info for field in ("법령일련번호", "법령ID", "법령명")
    ):
        return None
    return {str(key): value for key, value in node.items()}


def _has_basic_info(node: Mapping[str, Any]) -> bool:
    """법령 객체 또는 기본정보 객체에 안내 필드가 있는지 본다."""
    if any(field in node for field in BASIC_FIELDS):
        return True
    direct = _basic_object(node.get(BASIC_FIELD))
    return direct is not None and any(field in direct for field in BASIC_FIELDS)


def _value(value: Any) -> Any:
    """없거나 null인 필드는 빈 문자열로, `content`를 가진 값 객체는 그 글자로 바꾼다."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        content = value.get("content")
        if isinstance(content, str):
            return content
    return value
