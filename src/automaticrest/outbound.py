"""출구 — 밖으로 나가는 요청이 모두 지나는 한 곳. 켠 연결로만, 한도 안에서 보내고 기록한다."""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from contextlib import suppress
from email.utils import parsedate_to_datetime
from http.client import BadStatusLine, HTTPException, HTTPMessage, IncompleteRead
from typing import IO, NamedTuple

from automaticrest.audit import AuditLog, AuditLogError, PieceRef, request_content
from automaticrest.collect.client import (
    DEFAULT_TIMEOUT,
    MAX_ERROR_BODY_BYTES,
    MAX_RESPONSE_BYTES,
    SECRET_PARAM_NAMES,
    USER_AGENT,
    ApiCertificateError,
    ApiConnectionError,
    ApiLimitExceeded,
    CollectError,
    ascii_int,
    mask_secret_params,
    read_capped,
    read_limited,
)
from automaticrest.connections import LOOPBACK, ConnectionStore, get_connection
from automaticrest.limits import MAX_WAIT, LimitStore, RequestCounter, moment, retry_text

#: 다시 보내기 전에 기다리는 시간(초). 이 수만큼만 다시 보낸다.
RETRY_DELAYS = (2.0, 5.0, 15.0)

#: 응답이 도중에 끊기거나 HTTP의 모양이 아닐 때 나는 오류의 뿌리. 글에 받은 것이 들어 있을 수 있다.
BROKEN_REPLY: type[Exception] = HTTPException

#: 요청 한도를 넘었다는 HTTP 상태.
_LIMIT_STATUS = 429
#: 잠깐 뒤에 다시 보내면 될 수 있는 HTTP 상태.
_RETRIED_STATUSES = frozenset({502, 503, 504})
#: 잠깐 뒤에 다시 보내면 될 수 있는 오류 — 연결하지 못했거나 응답이 도중에 끊긴 것.
_RETRIED_ERRORS = (ApiConnectionError, BadStatusLine, IncompleteRead)
_CERTIFICATE_HELP = (
    "python.org에서 받은 파이썬을 쓰는 Mac이면 응용 프로그램의 Python 폴더에 있는 "
    "Install Certificates.command를 실행하세요. 그 밖에는 컴퓨터의 시각이 맞는지, "
    "보안 프로그램이나 회사 네트워크가 연결을 검사하는지 확인하세요."
)


class ConnectionDisabledError(CollectError):
    """꺼진 연결이라 요청을 보내지 않았을 때."""


class _Reply(NamedTuple):
    """받은 응답. `retry_after`는 서비스가 알려 준, 다시 보내기 전에 기다릴 시간(초)이다."""

    status: int
    body: bytes
    retry_after: float | None


class Outbound:
    """연결 하나의 출구. 수집기의 `transport`에 넘긴다.

    요청마다 연결이 켜져 있는지 다시 확인하므로, 수집하는 도중에 끄면 다음 요청부터 나가지
    않는다. 연결에 정해진 호스트가 아닌 곳으로도 보내지 않는다. 요청은 보내기 전과 끝난 뒤에
    감사 로그에 남기며, 남기지 못하면 `AuditLogError`를 내고 보내지 않는다.

    요청 한도를 지키려고 1분까지는 기다렸다 보내고, 더 기다려야 하면 보내지 않고
    `RequestLimitReached`를 낸다. 연결하지 못했거나 서비스가 잠깐 멈춘 것(502, 503, 504)이면
    `RETRY_DELAYS`만큼 쉬며 다시 보낸다. 서비스의 인증서를 확인하지 못했거나 서비스가 한도를
    넘었다고 답하면(429) 바로 멈춘다. `retry`가 거짓이면 다시 보내지 않는다.
    """

    def __init__(
        self,
        name: str,
        *,
        store: ConnectionStore | None = None,
        piece: PieceRef | None = None,
        audit: AuditLog | None = None,
        retry: bool = True,
    ) -> None:
        """연결 이름, 켜고 끈 상태를 읽을 곳, 기록에 함께 적을 수집의 조각, 감사 로그를 받는다."""
        self._connection = get_connection(name)
        self._store = ConnectionStore() if store is None else store
        self._audit = AuditLog() if audit is None else audit
        self._piece = piece
        self._retry = retry
        self._limits = LimitStore()
        self._counter = RequestCounter()

    def __call__(
        self,
        url: str,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes]:
        """요청을 보내 (상태 코드, 본문)을 돌려준다. 꺼진 연결이면 `ConnectionDisabledError`."""
        delays = RETRY_DELAYS if self._retry else ()
        for attempt, delay in enumerate(delays, start=1):
            wait = delay
            try:
                reply = self._send_once(url, timeout, headers, attempt)
            except ApiCertificateError:
                raise
            except _RETRIED_ERRORS:
                pass
            else:
                wait = max(delay, reply.retry_after or 0.0)
                if reply.status not in _RETRIED_STATUSES or wait > MAX_WAIT:
                    return reply.status, reply.body
            time.sleep(wait)
        reply = self._send_once(url, timeout, headers, len(delays) + 1)
        return reply.status, reply.body

    def post(
        self, path: str, body: bytes, timeout: float, headers: Mapping[str, str]
    ) -> tuple[int, bytes]:
        """연결의 주소에 본문을 실어 보내고 (상태 코드, 본문)을 돌려준다.

        한 번만 보낸다. 다시 보내는 때는 부른 쪽이 정한다. 응답이 도중에 끊긴 것도
        `ApiConnectionError`다.
        """
        url = f"{self._store.address(self._connection.name)}{path}"
        try:
            reply = self._send_once(url, timeout, headers, 1, body)
        except (BadStatusLine, IncompleteRead) as exc:
            error = ApiConnectionError(f"응답이 도중에 끊겼습니다({type(exc).__name__}).")
            error.cause = type(exc).__name__
            raise error from None
        return reply.status, reply.body

    def _send_once(
        self,
        url: str,
        timeout: float,
        headers: Mapping[str, str] | None,
        attempt: int,
        body: bytes | None = None,
    ) -> _Reply:
        """한도 안에서 요청을 한 번 보낸다. 다시 보내는 것도 여기에서 똑같이 세고 기록한다."""
        connection = self._connection
        self.require_enabled()
        address = urllib.parse.urlsplit(self._store.address(connection.name))
        request = _build_request(
            url, host=address.netloc, headers=headers, scheme=address.scheme, body=body
        )
        scope = connection.counted_as(urllib.parse.urlsplit(url).path)
        self._counter.take(scope, self._limits.get(connection.name), connection.title)
        # 한도를 지키려고 기다리는 동안 껐을 수 있다.
        self.require_enabled()
        content = request_content(
            request.get_method(),
            request.host,
            request.selector,
            key_param=connection.key_param,
            key_segment=connection.key_segment,
        )
        if body is not None:
            content = b"\n\n".join((content, body))
        sent = self._audit.request_started(
            connection.name, address.netloc, content, piece=self._piece, attempt=attempt
        )
        try:
            reply = _send(request, timeout)
        except BaseException as exc:
            # 기록하지 못해도 원래 오류를 올린다. 보내기 전의 기록은 이미 남아 있다.
            with suppress(AuditLogError):
                self._audit.request_failed(sent, exc)
            raise
        self._audit.request_received(sent, reply.status, len(reply.body))
        if reply.status == _LIMIT_STATUS:
            raise self._limit_exceeded(scope, reply.retry_after)
        return reply

    def require_enabled(self) -> None:
        """꺼진 연결이면 막은 일을 남기고 `ConnectionDisabledError`를 낸다."""
        connection = self._connection
        if self._store.is_enabled(connection.name):
            return
        host = self._store.host(connection.name)
        self._audit.request_blocked(connection.name, host, piece=self._piece)
        raise ConnectionDisabledError(
            f"{connection.title} 연결이 꺼져 있어 요청을 보내지 않았습니다. "
            f"켜려면 터미널에서 automaticrest connection enable {connection.name} 명령을 "
            "실행하세요."
        )

    def _limit_exceeded(self, scope: str, retry_after: float | None) -> ApiLimitExceeded:
        """한도를 넘었다는 응답의 오류. 서비스가 시각을 알려 주면 그때까지 요청을 멈춘다."""
        text = "요청 한도를 넘었다고 답했습니다."
        free = None if retry_after is None else self._counter.pause(scope, retry_after)
        if free is not None:
            text += f" {retry_text(free)}"
        error = ApiLimitExceeded(
            self._connection.name, str(_LIMIT_STATUS), text, status=_LIMIT_STATUS
        )
        error.retry_at = None if free is None else moment(free)
        return error


class JointOutbound:
    """연결 여럿을 함께 쓰는 수집의 출구. 요청마다 주소의 호스트를 맡은 연결로 보낸다.

    하나라도 꺼져 있으면 어느 쪽으로도 보내지 않는다. 그러지 않으면 목록만 받고 원본을 받기 전에
    멈춘다. 맡은 연결이 없는 호스트는 첫 연결이 거절한다.
    """

    def __init__(
        self,
        names: Sequence[str],
        *,
        piece: PieceRef | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        """연결 이름들과, 기록에 함께 적을 수집의 조각, 감사 로그를 받는다."""
        self._first = names[0]
        self._outlets = {name: Outbound(name, piece=piece, audit=audit) for name in names}
        self._names = {get_connection(name).host: name for name in names}

    def __call__(
        self,
        url: str,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes]:
        """요청을 보내 (상태 코드, 본문)을 돌려준다. 나머지는 `Outbound`와 같다."""
        for outlet in self._outlets.values():
            outlet.require_enabled()
        host = urllib.parse.urlsplit(url).netloc
        return self._outlets[self._names.get(host, self._first)](url, timeout, headers)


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
#: 이 PC로 보낼 때 쓰는 오프너. 컴퓨터에 프록시가 정해져 있어도 거치지 않는다.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())


def _build_request(
    url: str,
    *,
    host: str,
    headers: Mapping[str, str] | None = None,
    scheme: str = "https",
    body: bytes | None = None,
) -> urllib.request.Request:
    """`host`에 보낼 요청을 만든다. `body`가 있으면 POST이고, `headers`는 요청 헤더에 더한다.

    스킴이 `scheme`과 다르거나 호스트가 `host`와 다른 주소는 `ValueError`로 거부한다.
    """
    received = urllib.parse.urlsplit(url).scheme.lower()
    if received != scheme:
        raise ValueError(f"{scheme} 주소만 보낼 수 있습니다(받은 스킴: {received or '없음'}).")
    request_headers = {"User-Agent": USER_AGENT}
    if headers is not None:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=body, headers=request_headers)
    if request.host != host:
        raise ValueError(f"이 연결로는 {host}에만 요청을 보낼 수 있습니다.")
    return request


def _send(
    request: urllib.request.Request, timeout: float, *, max_bytes: int = MAX_RESPONSE_BYTES
) -> _Reply:
    """표준 라이브러리로 요청을 보내 응답을 돌려준다.

    HTTP 오류는 상태 코드와 본문으로 돌려준다. 리다이렉트는 따라가지 않고 3xx 상태 코드로
    돌려준다. 연결 실패는 `ApiConnectionError`이고, 인증서를 확인하지 못한 것이면
    `ApiCertificateError`다. 메시지의 주소에서 키 파라미터 값은 가린다.
    성공 응답은 `max_bytes`를 넘으면 오류지만, HTTP 오류 응답의 본문은 `max_bytes`와
    `MAX_ERROR_BODY_BYTES` 가운데 작은 값까지만 잘라 돌려준다.
    """
    local = urllib.parse.urlsplit(request.full_url).hostname in LOOPBACK
    try:
        with (_LOCAL_OPENER if local else _OPENER).open(request, timeout=timeout) as response:
            return _Reply(int(response.status), read_limited(response, max_bytes), None)
    except urllib.error.HTTPError as exc:
        with exc:
            body = read_capped(exc, min(max_bytes, MAX_ERROR_BODY_BYTES))
            return _Reply(int(exc.code), body, _retry_after(exc.headers.get("Retry-After")))
    except OSError as exc:
        raise _connection_error(exc, request.full_url) from None


def _connection_error(exc: OSError, url: str) -> ApiConnectionError:
    """연결하지 못한 오류를 만든다. 까닭은 종류의 이름만 적고, 원래 오류의 글은 옮기지 않는다."""
    # `URLError`는 처음에 난 오류를 `reason`에 담는다. 오류가 아니라 글만 담을 때도 있다.
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    first = reason if isinstance(reason, BaseException) else exc
    where = f"({type(first).__name__}): {mask_secret_params(url, SECRET_PARAM_NAMES)}"
    error = (
        ApiCertificateError(f"서비스의 인증서를 확인하지 못했습니다{where}\n{_CERTIFICATE_HELP}")
        if isinstance(first, ssl.SSLCertVerificationError)
        else ApiConnectionError(f"연결하지 못했습니다{where}")
    )
    error.cause = type(first).__name__
    return error


def _retry_after(value: str | None) -> float | None:
    """`Retry-After` 머리글을 기다릴 시간(초)으로 바꾼다. 없거나 읽을 수 없으면 `None`이다."""
    if value is None:
        return None
    seconds = ascii_int(value.strip())
    if seconds is not None:
        return float(seconds)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None
