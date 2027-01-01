"""국가법령정보 위원회 결정문 수집 프리셋.

받은 자료를 쓸 때는 출처를 표시한다. 개인정보 필드는 행과 오류에 넣지 않는다.
"""

from __future__ import annotations

import urllib.parse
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

DECISION_PATH = "/lawService.do"
TARGET_PARAM = "target"
ID_PARAM = "ID"
TYPE_PARAM = "type"
SOURCE = "법제처 국가법령정보센터"
KEY_ENV_VAR = LAW_KEY_ENV_VAR
RESERVED_FIELDS = frozenset({"대상", "출처"})

#: 위원회별 응답 필드. 바깥 키 이름에 의존하지 않는다.
FIELDS: dict[str, tuple[str, ...]] = {
    "ppc": (
        "결정문일련번호",
        "기관명",
        "결정",
        "회의종류",
        "안건번호",
        "안건명",
        "신청인",
        "의결연월일",
        "주문",
        "이유",
        "배경",
        "이의제기방법및기간",
        "주요내용",
        "의결일자",
        "위원서명",
        "별지",
        "결정요지",
    ),
    "nlrc": (
        "결정문일련번호",
        "기관명",
        "사건번호",
        "자료구분",
        "담당부서",
        "등록일",
        "제목",
        "내용",
        "판정사항",
        "판정요지",
        "판정결과",
        "각주번호",
        "각주내용",
    ),
    "fsc": (
        "결정문일련번호",
        "기관명",
        "의결번호",
        "안건명",
        "조치대상자의인적사항",
        "조치대상",
        "조치내용",
        "조치이유",
        "각주번호",
        "각주내용",
    ),
    "nhrck": (
        "결정문일련번호",
        "기관명",
        "위원회명",
        "사건명",
        "사건번호",
        "의결일자",
        "주문",
        "이유",
        "위원정보",
        "별지",
        "결정요지",
        "판단요지",
        "주문요지",
        "분류명",
        "결정유형",
        "신청인",
        "피신청인",
        "피해자",
        "피조사자",
        "원본다운로드URL",
        "바로보기URL",
        "결정례전문",
        "데이터기준일시",
    ),
    "acr": (
        "결정문일련번호",
        "기관명",
        "회의종류",
        "결정구분",
        "의안번호",
        "민원표시",
        "제목",
        "신청인",
        "대리인",
        "피신청인",
        "관계기관",
        "의결일",
        "주문",
        "이유",
        "별지",
        "의결문",
        "의결일자",
        "위원정보",
        "결정요지",
    ),
}
TARGETS = tuple(FIELDS)
PERSON_FIELDS = frozenset(
    {
        "신청인",
        "피신청인",
        "대리인",
        "피해자",
        "피조사자",
        "위원서명",
        "위원정보",
        "조치대상자의인적사항",
    }
)
FOOTNOTE_FIELDS = ("각주번호", "각주내용")


class CommitteeClient:
    """국가법령정보 위원회 결정문 API를 표준 라이브러리만으로 호출한다.

    OC는 직접 준 값을 먼저 쓰고, 없으면 `AUTOMATICREST_LAW_OC` 환경 변수를 읽는다.
    개인정보 필드는 행·파일·오류에 넣지 않는다. `transport`와 `limiter`는 테스트용이다.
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
        return f"CommitteeClient(oc={MASK})"

    def decision(self, target: str, item_id: str | int) -> dict[str, Any]:
        """결정문 하나를 대상 코드와 응답 필드로 돌려준다."""
        name = _check_target(target)
        decision_id = _check_item_id(item_id)
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(self._url(name, decision_id), self._timeout)
            row = _row_from_body(body, status, name)
        return mask_secret_in_rows([row], self._api_key.secret)[0]

    def _url(self, target: str, item_id: str) -> str:
        """결정문 조회 주소를 만든다."""
        query = {
            KEY_PARAM: self._api_key.secret,
            TARGET_PARAM: target,
            ID_PARAM: item_id,
            TYPE_PARAM: OUTPUT_TYPE,
        }
        return f"{BASE_URL}{DECISION_PATH}?{urllib.parse.urlencode(query)}"


def collect_committees(
    out_dir: Path,
    target: str,
    ids: Sequence[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """결정문 번호들을 모아 `<target>_decisions.csv`로 저장한다."""
    name = _check_target(target)
    decision_ids = _check_ids(ids)
    client = CommitteeClient(oc, transport=transport, limiter=limiter)
    rows = [client.decision(name, decision_id) for decision_id in decision_ids]
    return write_rows_csv(rows, Path(out_dir) / f"{name}_decisions.csv")


def _check_target(target: str) -> str:
    """지원하는 위원회 코드인지 확인한다."""
    token = target.strip() if isinstance(target, str) else ""
    if token not in FIELDS:
        raise ValueError(f"target은 {', '.join(TARGETS)} 중 하나여야 합니다.")
    return token


def _check_item_id(item_id: str | int) -> str:
    """양의 ASCII 정수인지 확인하고 같은 번호를 한 형태로 맞춘다."""
    if isinstance(item_id, bool):
        raise ValueError("ID는 양의 정수여야 합니다.")
    if isinstance(item_id, int):
        if item_id <= 0:
            raise ValueError("ID는 양의 정수여야 합니다.")
        return str(item_id)
    if not isinstance(item_id, str):
        raise ValueError("ID는 양의 정수여야 합니다.")
    token = item_id.strip()
    if not token or not token.isascii() or not token.isdigit() or not token.strip("0"):
        raise ValueError("ID는 양의 정수여야 합니다.")
    return token.lstrip("0")


def _check_ids(ids: Sequence[str | int]) -> list[str]:
    """번호 목록을 모두 검증하고 중복을 제거한다."""
    if isinstance(ids, (str, bytes)) or not isinstance(ids, Sequence):
        raise ValueError("IDs는 비어 있지 않은 번호 목록이어야 합니다.")
    checked = [_check_item_id(item_id) for item_id in ids]
    if not checked:
        raise ValueError("IDs는 비어 있지 않은 번호 목록이어야 합니다.")
    return list(dict.fromkeys(checked))


def _error_text(mapping: Mapping[str, Any] | None) -> str | None:
    """인증 실패 응답 글을 최상위 또는 `Response` 안에서 찾는다."""
    if mapping is None:
        return None
    envelope = _envelope_text(mapping)
    if envelope is not None:
        return envelope
    nested = mapping.get("Response")
    return _envelope_text(nested) if isinstance(nested, Mapping) else None


def _row_from_body(body: bytes, status: int, target: str) -> dict[str, Any]:
    """응답에서 필드 이름으로 결정문 객체를 찾아 행 하나로 바꾼다."""
    payload = decode_json(body)
    mapping = payload if isinstance(payload, Mapping) else None
    if status != HTTP_OK:
        envelope = _error_text(mapping)
        raise ApiError(SERVICE, str(status), envelope or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, _UNREADABLE_RESPONSE, status=status)
    envelope = _error_text(mapping)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    record = _find_record(payload, FIELDS[target])
    if record is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 결정문 필드가 없습니다.", status=status)
    return _normalise_record(record, target, status)


def _find_record(payload: object, fields: tuple[str, ...]) -> dict[str, Any] | None:
    """중첩 구조에서 지정 필드를 가진 첫 객체를 찾는다."""
    pending = [payload]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            if any(field in node for field in fields):
                return {str(key): value for key, value in node.items()}
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return None


def _normalise_record(record: Mapping[str, Any], target: str, status: int) -> dict[str, Any]:
    """응답 필드를 보존하지만 개인정보와 각주 목록은 정리한다."""
    row: dict[str, Any] = {"대상": target}
    known = FIELDS[target]
    for field in known:
        if field not in PERSON_FIELDS and field not in FOOTNOTE_FIELDS:
            row[field] = _value(record.get(field))
    for field, value in record.items():
        if (
            field in known
            or field.strip() in PERSON_FIELDS
            or field in FOOTNOTE_FIELDS
            or field in RESERVED_FIELDS
        ):
            continue
        row[field] = _value(value)
    if any(field in known for field in FOOTNOTE_FIELDS) or any(
        field in record for field in FOOTNOTE_FIELDS
    ):
        row["각주"] = _footnotes(record, status)
    row["출처"] = SOURCE
    return row


def _value(value: Any) -> Any:
    """없거나 null인 필드는 빈 문자열로 바꾸고, 겹친 개인정보 필드는 지운다."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return {
            field: _value(item) if item is not None else None
            for field, item in value.items()
            if str(field).strip() not in PERSON_FIELDS
        }
    if isinstance(value, list):
        return [_value(item) if item is not None else None for item in value]
    return value


def _footnotes(record: Mapping[str, Any], status: int) -> str:
    """각주 번호·내용을 줄 단위로 합치고 길이가 다르면 오류를 낸다."""
    numbers = _as_list(record.get(FOOTNOTE_FIELDS[0]))
    texts = _as_list(record.get(FOOTNOTE_FIELDS[1]))
    if all(_is_empty(value) for value in numbers + texts):
        return ""
    if len(numbers) != len(texts):
        raise ApiError(
            SERVICE,
            INVALID_RESPONSE,
            "각주번호와 각주내용의 수가 다릅니다.",
            status=status,
        )
    return "\n".join(
        f"{_text(number)} {_text(text)}" for number, text in zip(numbers, texts, strict=True)
    )


def _is_empty(value: Any) -> bool:
    """null이거나 빈 글자면 비어 있는 값으로 본다."""
    return value is None or (isinstance(value, str) and not value.strip())


def _as_list(value: Any) -> list[Any]:
    """한 객체는 한 항목 목록으로 감싸고, 빈 값은 없는 것으로 본다."""
    if _is_empty(value):
        return []
    if isinstance(value, list):
        return value
    return [value]


def _text(value: Any) -> str:
    """각주의 값을 문자열로 바꾸되 null만 빈 문자열로 한다."""
    return "" if value is None else str(value)
