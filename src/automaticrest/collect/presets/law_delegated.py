"""국가법령정보 위임법령 조회 프리셋 — 조문별 위임 관계 수집."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    MASK,
    ApiError,
    RateLimiter,
    Transport,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    ACCESS_DENIED,
    BASE_URL,
    HTTP_OK,
    INVALID_RESPONSE,
    KEY_ENV_VAR,
    KEY_PARAM,
    OUTPUT_TYPE,
    SERVICE,
    TARGET_PARAM,
    TYPE_PARAM,
    _envelope_text,
    _xml_envelope_text,
)

SERVICE_PATH = "/lawService.do"
TARGET = "lsDelegated"
SOURCE = "법제처 국가법령정보센터"
LAW_FIELDS = ("법령일련번호", "법령명", "법령ID", "공포일자", "공포번호", "시행일자")
ARTICLE_FIELDS = ("조문번호", "조문가지번호", "조문제목")
LINK_FIELDS = (
    "위임구분",
    "링크텍스트",
    "라인텍스트",
    "조항호목",
    "위임법령일련번호",
    "위임법령제목",
    "위임법령조문번호",
    "위임법령조문가지번호",
    "위임법령조문제목",
    "위임행정규칙일련번호",
    "위임행정규칙제목",
    "위임자치법규일련번호",
    "위임자치법규제목",
    "위임규정일련번호",
    "위임규정제목",
    "조약일련번호",
    "조약제목",
)
#: 위임법령 칸에 든 법령의 수. 둘 이상이면 그 조문이 어느 법령의 것인지 응답으로는 알 수 없다.
COUNT_FIELD = "위임법령후보수"
#: 후보가 여럿일 때 제목과 번호를 잇는 글자. 제목과 번호의 차례는 같다.
SEPARATOR = " | "
#: 위임받은 쪽의 조문을 담는 칸의 끝 글자(`위임법령조문정보`, `위임행정규칙조문정보`).
_PART_SUFFIX = "조문정보"
_LINK_FAMILIES = ("위임법령", "위임행정규칙", "위임자치법규", "위임규정", "조약")
_LAW_ID = re.compile(r"[0-9]{6}")


def _check_law_id(law_id: str) -> str:
    """법령ID가 ASCII 숫자 여섯 자리인지 확인한다."""
    if not isinstance(law_id, str) or _LAW_ID.fullmatch(law_id) is None:
        raise ValueError("법령ID는 숫자 여섯 자리여야 합니다.")
    return law_id


class LawDelegatedClient:
    """법령ID로 조문별 위임 관계를 조회한다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"LawDelegatedClient(oc={MASK})"

    def links(self, law_id: str) -> list[dict[str, Any]]:
        """법령의 위임 관계를 받은 순서대로 읽는다.

        한 조문이 여러 법령을 가리키면 서비스는 법령의 목록과 조문의 목록을 따로 주고 짝은
        알려 주지 않는다. 그때는 후보 법령을 모두 적고 그 수를 `위임법령후보수`에 남긴다.
        """
        identifier = _check_law_id(law_id)
        with masked_errors(self._api_key.secret):
            params = {
                KEY_PARAM: self._api_key.secret,
                TARGET_PARAM: TARGET,
                "ID": identifier,
                TYPE_PARAM: OUTPUT_TYPE,
            }
            url = f"{BASE_URL}{SERVICE_PATH}?{urllib.parse.urlencode(params)}"
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            rows = _links_from_body(body, status)
        return mask_secret_in_rows(rows, self._api_key.secret)


def _links_from_body(body: bytes, status: int) -> list[dict[str, Any]]:
    """응답을 위임 관계마다의 행으로 푼다. 오류 모양이면 `ApiError`."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        raise ApiError(SERVICE, str(status), "요청에 실패했습니다.", status=status)
    if payload is None:
        if _xml_envelope_text(body) is not None or _error_page(body):
            raise ApiError(SERVICE, ACCESS_DENIED, "인증에 실패했습니다.", status=status)
        raise _invalid("응답을 해석하지 못했습니다.")
    if _envelope_text(payload) is not None or _nested_envelope_text(payload) is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, "인증에 실패했습니다.", status=status)
    root = payload.get(TARGET)
    law = root.get("법령") if isinstance(root, dict) else None
    info = law.get("법령정보") if isinstance(law, dict) else None
    if not isinstance(law, dict) or not isinstance(info, dict):
        raise _invalid("응답에 법령 정보가 없습니다.")
    shared = {name: _scalar(info.get(name)) for name in LAW_FIELDS}
    rows: list[dict[str, Any]] = []
    for unit in _objects(law.get("위임조문정보")):
        articles = _objects(unit.get("조정보"))
        if len(articles) != 1:
            raise _invalid("위임 관계의 조문이 하나가 아닙니다.")
        article = {name: _scalar(articles[0].get(name)) for name in ARTICLE_FIELDS}
        for entry in _objects(unit.get("위임정보")):
            for link in _links(entry):
                blank = {**dict.fromkeys(LINK_FIELDS, ""), COUNT_FIELD: 1}
                rows.append({**shared, **article, **blank, **link, "출처": SOURCE})
    return rows


def _links(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """위임정보 하나를 위임받은 쪽의 조문마다 나눈다. 조문이 없으면 하나다."""
    own: dict[str, Any] = {}
    sizes: dict[str, int] = {}
    parts: list[tuple[str, dict[str, Any]]] = []
    for name, value in entry.items():
        if name.endswith(_PART_SUFFIX):
            family = name.removesuffix(_PART_SUFFIX)
            parts.extend((family, part) for part in _objects(value))
        elif isinstance(value, list):
            texts = [str(_scalar(item)) for item in value]
            own[name] = texts[0] if len(set(texts)) == 1 else SEPARATOR.join(texts)
            sizes[name] = len(texts)
        else:
            own[name] = _scalar(value)
    if not parts:
        return [{**own, COUNT_FIELD: max([1, *sizes.values()])}] if own else []
    links = []
    for family, part in parts:
        # 법령과 행정규칙의 조문이 함께 오면, 다른 쪽의 제목과 번호는 물려주지 않는다.
        others = tuple(name for name in _LINK_FAMILIES if name != family)
        kept = {name: value for name, value in own.items() if not name.startswith(others)}
        # 버린 칸은 빼고, 남긴 칸의 목록 길이로 후보 수를 다시 센다.
        candidates = max([1, *(size for name, size in sizes.items() if name in kept)])
        links.append(
            {
                **kept,
                COUNT_FIELD: candidates,
                **{name: _scalar(value) for name, value in part.items()},
            }
        )
    return links


def _nested_envelope_text(payload: dict[str, Any]) -> str | None:
    """`Response` 아래에 겹쳐 온 인증 실패 응답이면 그 글을 돌려준다."""
    nested = payload.get("Response")
    return _envelope_text(nested) if isinstance(nested, dict) else None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "<body", "error500")
    )


def _objects(value: Any) -> list[dict[str, Any]]:
    """객체의 목록을 꺼낸다. 하나면 목록 없이 객체로 오고, 없으면 빈 목록이다."""
    if value is None or value == "":
        return []
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(item, dict) for item in items):
        raise _invalid("위임 관계의 모양이 정해진 것과 다릅니다.")
    return items


def _scalar(value: Any) -> Any:
    """값 하나를 다듬지 않고 읽는다. 없는 값은 빈칸이고, 안에 다른 값이 든 것은 거부한다."""
    if isinstance(value, (dict, list)):
        raise _invalid("위임 관계의 모양이 정해진 것과 다릅니다.")
    return "" if value is None else value


def _invalid(message: str) -> ApiError:
    """응답 모양이 정해진 것과 다를 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, message, status=HTTP_OK)


def collect_law_delegated(
    out_dir: Path,
    law_ids: Iterable[str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """위임 관계를 모아 law_delegated.csv로 저장한다."""
    if isinstance(law_ids, str):
        raise ValueError("법령ID 목록을 입력해 주세요.")
    identifiers = list(dict.fromkeys(_check_law_id(value) for value in law_ids))
    if not identifiers:
        raise ValueError("법령ID를 하나 이상 입력해 주세요.")
    client = LawDelegatedClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    for law_id in identifiers:
        rows.extend(client.links(law_id))
    return write_rows_csv(rows, Path(out_dir) / "law_delegated.csv")
