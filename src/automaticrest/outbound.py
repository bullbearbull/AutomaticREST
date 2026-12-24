"""출구 — 밖으로 나가는 요청이 모두 지나는 한 곳. 켠 연결로만 보내고 감사 로그에 남긴다."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from contextlib import suppress
from http.client import HTTPMessage
from typing import IO

from automaticrest import __version__
from automaticrest.audit import AuditLog, AuditLogError, PieceRef, request_content
from automaticrest.collect.client import (
    DEFAULT_TIMEOUT,
    MAX_ERROR_BODY_BYTES,
    MAX_RESPONSE_BYTES,
    SECRET_PARAM_NAMES,
    ApiConnectionError,
    CollectError,
    mask_secret_params,
    read_capped,
    read_limited,
)
from automaticrest.connections import ConnectionStore, get_connection

_USER_AGENT = f"automaticrest/{__version__}"


class ConnectionDisabledError(CollectError):
    """꺼진 연결이라 요청을 보내지 않았을 때."""


class Outbound:
    """연결 하나의 출구. 수집기의 `transport`에 넘긴다.

    요청마다 연결이 켜져 있는지 다시 확인하므로, 수집하는 도중에 끄면 다음 요청부터 나가지
    않는다. 연결에 정해진 호스트가 아닌 곳으로도 보내지 않는다. 요청은 보내기 전과 끝난 뒤에
    감사 로그에 남기며, 남기지 못하면 `AuditLogError`를 내고 보내지 않는다.
    """

    def __init__(
        self,
        name: str,
        *,
        store: ConnectionStore | None = None,
        piece: PieceRef | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        """연결 이름, 켜고 끈 상태를 읽을 곳, 기록에 함께 적을 수집의 조각, 감사 로그를 받는다."""
        self._connection = get_connection(name)
        self._store = ConnectionStore() if store is None else store
        self._audit = AuditLog() if audit is None else audit
        self._piece = piece

    def __call__(
        self,
        url: str,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes]:
        """연결이 켜져 있으면 요청을 보내고, 꺼져 있으면 `ConnectionDisabledError`를 낸다."""
        connection = self._connection
        if not self._store.is_enabled(connection.name):
            self._audit.request_blocked(connection.name, connection.host, piece=self._piece)
            raise ConnectionDisabledError(
                f"{connection.title} 연결이 꺼져 있어 요청을 보내지 않았습니다. "
                f"켜려면 터미널에서 automaticrest connection enable {connection.name} 명령을 "
                "실행하세요."
            )
        request = _build_request(url, host=connection.host, headers=headers)
        content = request_content(
            request.get_method(),
            request.host,
            request.selector,
            key_param=connection.key_param,
            key_segment=connection.key_segment,
        )
        sent = self._audit.request_started(
            connection.name, connection.host, content, piece=self._piece
        )
        try:
            status, body = _send(request, timeout)
        except BaseException as exc:
            # 기록하지 못해도 원래 오류를 올린다. 보내기 전의 기록은 이미 남아 있다.
            with suppress(AuditLogError):
                self._audit.request_failed(sent, exc)
            raise
        self._audit.request_received(sent, status, len(body))
        return status, body


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """리다이렉트를 따라가지 않는 핸들러 — 3xx는 `HTTPError`로 올라온다."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """어떤 3xx에도 새 요청을 만들지 않는다(`None`)."""
        return None


#: 리다이렉트를 따라가지 않는 오프너. 3xx 응답은 `HTTPError`로 돌아온다.
_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _build_request(
    url: str, *, host: str, headers: Mapping[str, str] | None = None
) -> urllib.request.Request:
    """`host`에 보낼 GET 요청을 만든다. `headers`는 요청 헤더에 더한다.

    HTTPS가 아니거나 호스트가 `host`와 다른 주소는 `ValueError`로 거부한다.
    """
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme != "https":
        raise ValueError(f"https 주소만 보낼 수 있습니다(받은 스킴: {scheme or '없음'}).")
    request_headers = {"User-Agent": _USER_AGENT}
    if headers is not None:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    if request.host != host:
        raise ValueError(f"이 연결로는 {host}에만 요청을 보낼 수 있습니다.")
    return request


def _send(
    request: urllib.request.Request, timeout: float, *, max_bytes: int = MAX_RESPONSE_BYTES
) -> tuple[int, bytes]:
    """표준 라이브러리로 요청을 보내 (상태 코드, 본문)을 돌려준다.

    HTTP 오류는 상태 코드와 본문으로 돌려준다. 리다이렉트는 따라가지 않고 3xx 상태 코드로
    돌려준다. 연결 실패는 `ApiConnectionError`이며, 메시지의 주소에서 키 파라미터 값은 가린다.
    성공 응답은 `max_bytes`를 넘으면 오류지만, HTTP 오류 응답의 본문은 `max_bytes`와
    `MAX_ERROR_BODY_BYTES` 가운데 작은 값까지만 잘라 돌려준다.
    """
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return int(response.status), read_limited(response, max_bytes)
    except urllib.error.HTTPError as exc:
        with exc:
            return int(exc.code), read_capped(exc, min(max_bytes, MAX_ERROR_BODY_BYTES))
    except OSError as exc:
        masked = mask_secret_params(request.full_url, SECRET_PARAM_NAMES)
        raise ApiConnectionError(f"연결하지 못했습니다({type(exc).__name__}): {masked}") from None
