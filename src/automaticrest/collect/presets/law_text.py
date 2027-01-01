"""국가법령정보 법령 전문 프리셋 — 법령 하나의 현재 조문을 부분마다 나눠 받는다."""

from __future__ import annotations

import re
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
    decode_json_object,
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
    TYPE_PARAM,
)

SERVICE_PATH = "/lawService.do"
TARGET_PARAM = "target"
ID_PARAM = "ID"
LAW_TARGET = "eflaw"
SOURCE = "법제처 국가법령정보센터"
_UNREADABLE = "응답을 해석하지 못했습니다."
_DENIED = "인증에 실패했습니다."
_LAW_ID = re.compile(r"\d{6}", re.ASCII)
_NUMBER = {"항": "항번호", "호": "호번호", "목": "목번호"}
#: 가지번호의 칸. 호번호가 `1의6.`처럼 한 칸으로 오면 비어 있다.
_BRANCH = {"항": "항가지번호", "호": "호가지번호", "목": "목가지번호"}
_TEXT = {"항": "항내용", "호": "호내용", "목": "목내용"}
_NEXT = {"항": "호", "호": "목"}
#: 단계마다 아래에 올 수 있는 부분. 다른 자리에 오면 글이 빠지지 않게 멈춘다.
_BELOW = {"항": ("호", "목"), "호": ("목",), "목": ()}
_CTX = (
    "조문번호",
    "조문가지번호",
    "항번호",
    "항가지번호",
    "호번호",
    "호가지번호",
    "목번호",
    "목가지번호",
    "조문제목",
    "조문시행일자",
)


class LawTextClient:
    """법령ID 하나의 현재 전문을 부분마다 한 행씩 받는다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC를 정하고 전송·간격 제한 도구를 준비한다."""
        self._api_key = resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: Transport = urllib_transport if transport is None else transport
        self._limiter = RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 끝자리도 보이지 않게 모두 가린다."""
        return f"LawTextClient(oc={MASK})"

    def text(self, law_id: str) -> list[dict[str, Any]]:
        """법령ID 하나의 전문을 나눈 행 목록을 돌려준다."""
        checked = _check_law_id(law_id)
        with masked_errors(self._api_key.secret):
            url = self._url(checked)
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            rows = _rows_from_body(body, status, checked)
        return mask_secret_in_rows(rows, self._api_key.secret)

    def _url(self, law_id: str) -> str:
        """OC를 붙인 전문 조회 주소를 만든다."""
        query = {
            KEY_PARAM: self._api_key.secret,
            TARGET_PARAM: LAW_TARGET,
            ID_PARAM: law_id,
            TYPE_PARAM: OUTPUT_TYPE,
        }
        return f"{BASE_URL}{SERVICE_PATH}?{urllib.parse.urlencode(query)}"


def collect_law_text(
    out_dir: Path,
    law_ids: Iterable[str],
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
) -> Path:
    """법령마다 전문을 받아 `law_text.csv`로 저장하고 그 경로를 돌려준다."""
    ids = list(dict.fromkeys(_check_law_id(law_id) for law_id in law_ids))
    if not ids:
        raise ValueError("법령ID가 하나도 없습니다.")
    client = LawTextClient(oc, transport=transport, limiter=limiter)
    rows: list[dict[str, Any]] = []
    for law_id in ids:
        rows.extend(client.text(law_id))
    return write_rows_csv(rows, Path(out_dir) / "law_text.csv")


def _check_law_id(law_id: object) -> str:
    """법령ID가 여섯 자리 ASCII 숫자인지 확인하고 다듬어 돌려준다."""
    token = law_id.strip() if isinstance(law_id, str) else ""
    if _LAW_ID.fullmatch(token) is None:
        raise ValueError("법령ID는 여섯 자리 숫자여야 합니다.")
    return token


def _envelope(payload: Mapping[str, Any] | None) -> str | None:
    """인증 실패 응답(`result`·`msg`)이면 두 글을 이어 돌려주고, 아니면 `None`."""
    if payload is None:
        return None
    result, msg = payload.get("result"), payload.get("msg")
    if not isinstance(result, str) or not isinstance(msg, str):
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _UNREADABLE


def _response_envelope(
    body: bytes, payload: Mapping[str, Any] | None, *, include_html: bool = True
) -> str | None:
    """인증 오류 응답이면 안내 글을 돌려주고, 아니면 `None`."""
    if payload is not None:
        envelope = _envelope(payload)
        if envelope is not None:
            return envelope
        nested = payload.get("Response")
        return _envelope(nested) if isinstance(nested, Mapping) else None
    if include_html and _error_page(body):
        return _DENIED
    root = _xml_root(body)
    if root is None or root.tag != "Response":
        return None
    result = root.findtext("result")
    msg = root.findtext("msg")
    if not isinstance(result, str) or not isinstance(msg, str):
        return None
    return " ".join(part for part in (result.strip(), msg.strip()) if part) or _UNREADABLE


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


def _invalid(message: str, status: int) -> ApiError:
    """응답 모양이 정해진 것과 다를 때의 오류를 만든다."""
    return ApiError(SERVICE, INVALID_RESPONSE, message, status=status)


def _rows_from_body(body: bytes, status: int, law_id: str) -> list[dict[str, Any]]:
    """응답 본문을 부분마다의 행으로 푼다. 오류 모양이면 `ApiError`."""
    payload = decode_json_object(body)
    if status != HTTP_OK:
        message = _response_envelope(body, payload, include_html=False)
        raise ApiError(SERVICE, str(status), message or _UNREADABLE, status=status)
    envelope = _response_envelope(body, payload)
    if envelope is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
    if payload is None:
        raise _invalid(_UNREADABLE, status)
    root = payload.get("법령")
    if not isinstance(root, dict):
        raise _invalid("응답에 법령 정보가 없습니다.", status)
    return _law_rows(root, law_id, status)


def _law_rows(root: dict[str, Any], law_id: str, status: int) -> list[dict[str, Any]]:
    """법령 하나의 기본정보·조문·부칙을 차례대로 행으로 만든다."""
    info = root.get("기본정보")
    if not isinstance(info, dict):
        raise _invalid("응답에 기본정보가 없습니다.", status)
    base = {
        "법령ID": _scalar(info.get("법령ID"), status) or law_id,
        "법령키": _scalar(root.get("법령키"), status),
        "법령명": _scalar(info.get("법령명_한글"), status),
        "법종구분": _scalar(info.get("법종구분"), status),
        "소관부처": _scalar(info.get("소관부처"), status),
        "공포일자": _scalar(info.get("공포일자"), status),
        "공포번호": _scalar(info.get("공포번호"), status),
        "시행일자": _scalar(info.get("시행일자"), status),
    }
    rows: list[dict[str, Any]] = []
    for unit in _units(root, "조문", "조문단위", status):
        _add_article(unit, base, rows, status)
    for unit in _units(root, "부칙", "부칙단위", status):
        _add_preamble(unit, base, rows, status)
    return rows


def _units(root: dict[str, Any], name: str, unit_key: str, status: int) -> list[Any]:
    """`조문`·`부칙` 안의 단위 목록을 꺼낸다. 한 객체로 와도 감싸고, 없으면 빈 목록이다."""
    section = root.get(name)
    if section is None:
        return []
    if not isinstance(section, dict):
        raise _invalid("한 부분의 모양이 정해진 것과 다릅니다.", status)
    if section and unit_key not in section:
        raise _invalid("한 부분의 모양이 정해진 것과 다릅니다.", status)
    value = section.get(unit_key)
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return value
    raise _invalid("한 부분의 모양이 정해진 것과 다릅니다.", status)


def _scalar(value: Any, status: int) -> str:
    """값 하나를 글자로 읽는다. `content`를 가진 객체도 받는다."""
    if value is None:
        return ""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        content = value.get("content")
        if content is None:
            return ""
        if isinstance(content, str):
            return clean_text(content)
    raise _invalid("값의 모양이 정해진 것과 다릅니다.", status)


def _text(value: Any, status: int) -> str:
    """본문을 줄바꿈으로 이어 읽는다. 문자열·문자열 목록·목록의 목록을 받는다."""
    if value is None:
        return ""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return "\n".join(_text(item, status) for item in value)
    raise _invalid("본문의 모양이 정해진 것과 다릅니다.", status)


def _row(
    base: dict[str, str], rows: list[dict[str, Any]], kind: str, ctx: dict[str, str], text: str
) -> dict[str, Any]:
    """부모의 값을 물려받은 행 하나를 만들어 붙이고 돌려준다."""
    row: dict[str, Any] = {**base, "순서": len(rows) + 1, "구분": kind}
    row.update({name: ctx[name] for name in _CTX})
    row["내용"] = text
    row["조문참고자료"] = ""
    row["출처"] = SOURCE
    rows.append(row)
    return row


def _add_article(unit: Any, base: dict[str, str], rows: list[dict[str, Any]], status: int) -> None:
    """조문단위 하나를 행과 그 아래 항·호·목 행으로 만든다."""
    if not isinstance(unit, dict):
        raise _invalid("조문단위가 객체가 아닙니다.", status)
    heading = _scalar(unit.get("조문여부"), status) == "전문"
    title = _scalar(unit.get("조문제목"), status)
    ctx = {
        "조문번호": _scalar(unit.get("조문번호"), status),
        "조문가지번호": _scalar(unit.get("조문가지번호"), status),
        **dict.fromkeys((*_NUMBER.values(), *_BRANCH.values()), ""),
        "조문제목": "" if heading else title,
        "조문시행일자": _scalar(unit.get("조문시행일자"), status),
    }
    row = _row(base, rows, "제목" if heading else "조", ctx, _text(unit.get("조문내용"), status))
    row["조문참고자료"] = _text(unit.get("조문참고자료"), status)
    child = {**ctx, "조문제목": title}
    for level in ("항", "호", "목"):
        if level in unit:
            _add_level(_nodes(unit[level], status), level, child, base, rows, status)


def _add_level(
    nodes: list[Any],
    level: str,
    ctx: dict[str, str],
    base: dict[str, str],
    rows: list[dict[str, Any]],
    status: int,
) -> None:
    """항·호·목 단위들을 차례로 행으로 만들고 아래 단계로 내려간다."""
    for node in nodes:
        if not isinstance(node, dict):
            raise _invalid("조문 아래 부분이 객체가 아닙니다.", status)
        number = _scalar(node.get(_NUMBER[level]), status)
        body = _text(node.get(_TEXT[level]), status)
        if any(key in node for key in _NUMBER if key not in _BELOW[level]):
            raise _invalid("조문 아래 부분의 모양이 정해진 것과 다릅니다.", status)
        branch = _scalar(node.get(_BRANCH[level]), status)
        here = {**ctx, _NUMBER[level]: number, _BRANCH[level]: branch}
        if number or body:
            _row(base, rows, level, here, body)
        lower = _NEXT.get(level)
        if lower is not None and lower in node:
            _add_level(_nodes(node[lower], status), lower, here, base, rows, status)
        if level == "항" and "목" in node:
            _add_level(_nodes(node["목"], status), "목", here, base, rows, status)


def _nodes(value: Any, status: int) -> list[Any]:
    """단위 목록을 꺼낸다. 한 객체로 와도 감싸고, 없으면 빈 목록이다."""
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return value
    raise _invalid("한 부분의 모양이 정해진 것과 다릅니다.", status)


def _add_preamble(unit: Any, base: dict[str, str], rows: list[dict[str, Any]], status: int) -> None:
    """부칙단위 하나를 부칙 행으로 만든다."""
    if not isinstance(unit, dict):
        raise _invalid("부칙단위가 객체가 아닙니다.", status)
    empty = dict.fromkeys(_CTX, "")
    row = _row(base, rows, "부칙", empty, _text(unit.get("부칙내용"), status))
    row["부칙공포일자"] = _scalar(unit.get("부칙공포일자"), status)
    row["부칙공포번호"] = _scalar(unit.get("부칙공포번호"), status)
