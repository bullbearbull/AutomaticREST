"""국가법령정보 판례 본문 조회 프리셋."""

from __future__ import annotations

import urllib.parse
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    MASK,
    ApiError,
    DtdDeclarationError,
    RateLimiter,
    Transport,
    decode_json,
    mask_secret_in_rows,
    masked_errors,
    reject_dtd_declarations,
    resolve_api_key,
    urllib_transport,
    write_rows_csv,
)
from automaticrest.collect.presets.html_text import clean_text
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
)

TARGET = "prec"
SERVICE_PATH = "/lawService.do"
SOURCE = "법제처 국가법령정보센터"
_DENIED = "인증에 실패했습니다."
#: 본문을 JSON으로 주지 않는 판례(국세청 판례 등)와 없는 번호에 오는 안내 글. 둘은 구분되지 않는다.
_NO_TEXT_KEY = "Law"
_NO_TEXT = "일치하는 판례가 없습니다"
FIELDS = (
    "판례정보일련번호",
    "사건명",
    "사건번호",
    "선고일자",
    "선고",
    "법원명",
    "법원종류코드",
    "사건종류명",
    "사건종류코드",
    "판결유형",
    "판시사항",
    "판결요지",
    "참조조문",
    "참조판례",
    "판례내용",
)


def _check_prec_id(prec_id: str | int) -> str:
    """판례일련번호가 양의 ASCII 숫자열인지 확인한다."""
    if isinstance(prec_id, int) and not isinstance(prec_id, bool) and prec_id > 0:
        return str(prec_id)
    if (
        not isinstance(prec_id, str)
        or not prec_id.isascii()
        or not prec_id.isdigit()
        or not prec_id.lstrip("0")
    ):
        raise ValueError("판례일련번호는 양의 정수여야 합니다.")
    return prec_id.lstrip("0")


class PrecTextClient:
    """판례일련번호로 판례 정보를 조회한다."""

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
        return f"PrecTextClient(oc={MASK})"

    def text(self, prec_id: str | int) -> dict[str, Any]:
        """판례 정보와 본문 상태를 한 행으로 읽는다.

        `본문상태`가 `없음`이면 국세청 판례처럼 본문을 JSON으로 주지 않거나 없는 번호다.
        """
        identifier = _check_prec_id(prec_id)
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
            row = _row_from_body(body, status, identifier)
        return mask_secret_in_rows([row], self._api_key.secret)[0]


def _find_decision(payload: object) -> dict[str, Any] | None:
    """바깥 키에 기대지 않고 안내서의 필드가 가장 많은 객체를 찾는다."""
    pending = [payload]
    best: dict[str, Any] | None = None
    best_count = 0
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            count = sum(name in node for name in FIELDS)
            if count > best_count:
                best = node
                best_count = count
            pending.extend(reversed(list(node.values())))
    return best


def _has_no_text(body: bytes, payload: object) -> bool:
    """본문 대신 안내 글만 온 응답인지 본다."""
    if isinstance(payload, dict):
        text = payload.get(_NO_TEXT_KEY)
        return isinstance(text, str) and _NO_TEXT in text
    root = _xml_root(body)
    if root is None or root.tag != _NO_TEXT_KEY or len(root) != 0:
        return False
    return _NO_TEXT in (root.text or "")


def _response_envelope(body: bytes, payload: object) -> str | None:
    """HTTP 200 인증 오류 응답이면 안내 글을 돌려주고, 아니면 `None`."""
    if isinstance(payload, dict):
        envelope = _envelope_text(payload)
        if envelope is not None:
            return envelope
        nested = payload.get("Response")
        return _envelope_text(nested) if isinstance(nested, Mapping) else None
    if _error_page(body):
        return _DENIED
    root = _xml_root(body)
    if root is None or root.tag != "Response":
        return None
    result = root.findtext("result")
    msg = root.findtext("msg")
    if not isinstance(result, str) or not isinstance(msg, str):
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _DENIED


def _xml_root(body: bytes) -> ElementTree.Element | None:
    """본문이 XML 문서면 뿌리 요소를 돌려준다."""
    text = body.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text.startswith(b"<"):
        return None
    try:
        reject_dtd_declarations(text)
        return ElementTree.fromstring(text)
    except (DtdDeclarationError, ElementTree.ParseError):
        return None


def _error_page(body: bytes) -> bool:
    """응답이 브라우저용 오류 문서인지 본다."""
    text = body.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
    if text.startswith("<!doctype html"):
        return True
    return text.startswith(("<html>", "<html ")) and any(
        marker in text for marker in ("<head", "<body", "error500")
    )


def _row_from_body(body: bytes, status: int, prec_id: str) -> dict[str, Any]:
    """오류 응답과 본문이 없는 판례를 구분한다."""
    payload = decode_json(body)
    if status != HTTP_OK:
        raise ApiError(SERVICE, str(status), "요청에 실패했습니다.", status=status)
    if _response_envelope(body, payload) is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, _DENIED, status=status)
    if not isinstance(payload, (dict, list)) and not _has_no_text(body, payload):
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답을 해석하지 못했습니다.", status=status)
    decision = _find_decision(payload)
    if decision is None and _has_no_text(body, payload):
        decision = {"판례정보일련번호": prec_id}
    if decision is None:
        raise ApiError(SERVICE, INVALID_RESPONSE, "응답에 판례 정보가 없습니다.", status=status)
    result: dict[str, Any] = dict.fromkeys(FIELDS, "")
    for name, value in decision.items():
        if value is None:
            result[name] = ""
        elif isinstance(value, str):
            result[name] = clean_text(value)
        else:
            result[name] = value
    content = result["판례내용"]
    if not isinstance(content, str):
        raise ApiError(SERVICE, INVALID_RESPONSE, "판례 본문이 문자열이 아닙니다.", status=status)
    result["본문상태"] = "있음" if content.strip() else "없음"
    result["출처"] = SOURCE
    return result


def collect_prec_texts(
    out_dir: Path,
    prec_ids: Iterable[str | int],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """판례 본문을 모아 prec_texts.csv로 저장한다."""
    if isinstance(prec_ids, str):
        raise ValueError("판례일련번호 목록을 입력해 주세요.")
    identifiers = list(dict.fromkeys(_check_prec_id(value) for value in prec_ids))
    if not identifiers:
        raise ValueError("판례일련번호를 하나 이상 입력해 주세요.")
    client = PrecTextClient(oc, transport=transport, limiter=limiter)
    rows = [client.text(prec_id) for prec_id in identifiers]
    return write_rows_csv(rows, Path(out_dir) / "prec_texts.csv")
