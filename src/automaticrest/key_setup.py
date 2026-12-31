"""화면이 부르는 함수 — 연결마다 키가 있는지 보고, 새 키를 넣고, 맞는 키인지 확인한다.

돌려주는 것은 그대로 JSON으로 바꿀 수 있는 사전이고, 키는 끝 4자리도 담지 않는다. 오류의 글과
감사 로그에도 키를 남기지 않는다. 여러 스레드가 함께 불러도 된다. 이미 있는 키를 바꾸고 지우는
함수는 없다. 그것은 사람이 터미널에서 한다. 데이터를 보내는 곳인 `db` 연결은 다루지 않는다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Literal, TypedDict

from automaticrest.audit import AuditLog
from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    ApiLimitExceeded,
    ApiResponseTooLargeError,
)
from automaticrest.collect.presets import (
    data_go_kr,
    ecos,
    edinet,
    finlife,
    fred,
    kma_forecast,
    kosis,
    krx,
    law_go_kr,
    opendart,
    openfiscal,
    sec,
)
from automaticrest.connections import (
    CONNECTIONS,
    DATABASE,
    Connection,
    ConnectionStore,
    get_connection,
    with_particle,
)
from automaticrest.keys import (
    FoundKey,
    KeyDetails,
    KeyLockedError,
    KeyStore,
    KeyStoreError,
    Source,
    read_key,
)
from automaticrest.limits import RequestLimitReached
from automaticrest.outbound import BROKEN_REPLY, Outbound

KeyState = Literal["saved", "missing", "locked", "unreadable"]
Result = Literal["ok", "wrong", "needs_approval", "unreachable", "limited"]

#: 확인하는 요청 하나의 응답을 기다리는 시간(초).
_TIMEOUT = 20.0
#: 서비스가 보낸 글에서 옮겨 적는 길이.
_MAX_TEXT = 300
_KOREA = timezone(timedelta(hours=9))


class ConnectionInfo(TypedDict):
    """연결 하나와 그 키의 상태. 날짜는 `2028-12-31` 모양의 글이다."""

    connection: str
    title: str
    enabled: bool
    #: 키를 부르는 이름. SEC는 키 대신 "연락처"를 받는다.
    key_label: str
    needs_key: bool
    #: 다른 연결의 키를 함께 쓰면 그 연결의 이름.
    shares_key_with: str | None
    #: 키가 필요 없는 연결이면 `None`이다.
    key: KeyState | None
    stored_in: Source | None
    issued_on: str | None
    expires_on: str | None
    days_left: int | None
    signup_url: str | None
    signup_note: str
    terms: str


class KeyCheck(TypedDict):
    """키를 확인한 결과. `message`는 사람이 읽는 한 줄이다."""

    connection: str
    result: Result
    message: str
    signup_url: str | None
    #: 한도 때문에 확인하지 못했을 때, 다시 할 수 있는 시각(ISO 8601). 모르면 `None`이다.
    retry_at: str | None


def list_connections(*, audit: AuditLog | None = None) -> list[ConnectionInfo]:
    """모든 연결과 키의 상태. 읽지 못한 키가 있어도 나머지는 그대로 알려 준다.

    맥의 확인 창은 띄우지 않는다. 사람이 허락해야 읽을 수 있는 키는 `locked`다.
    """
    keys, connections = KeyStore(audit=audit), ConnectionStore(audit=audit)
    return [
        _describe(connection, keys, connections)
        for name, connection in CONNECTIONS.items()
        if name != DATABASE
    ]


def add_key(
    name: str,
    value: str,
    *,
    issued_on: date | str | None = None,
    expires_on: date | str | None = None,
    note: str = "",
    audit: AuditLog | None = None,
) -> ConnectionInfo:
    """새 키를 보관하고 그 연결의 상태를 돌려준다. 연결은 켜지 않는다.

    이미 키가 있으면 바꾸지 않고 `KeyExistsError`를, 맥이 읽지 못하게 해서 있는지 알 수 없으면
    `KeyLockedError`를 낸다. 키나 날짜, 메모의 모양이 틀리면 `ValueError`다.
    """
    connection = _shown(name)
    keys = KeyStore(audit=audit)
    keys.add(name, value, KeyDetails(_day(issued_on), _day(expires_on), note.strip()))
    return _describe(connection, keys, ConnectionStore(audit=audit))


def check_key(
    name: str,
    *,
    value: str | None = None,
    enable: bool = False,
    audit: AuditLog | None = None,
) -> KeyCheck:
    """그 서비스에 가벼운 요청을 한 번 보내 키를 쓸 수 있는지 본다. 요청은 한도에 센다.

    `value`를 주면 보관하지 않고 그 키로 확인하고, 주지 않으면 보관한 키로 확인한다. 보관한 키도
    없으면 `MissingApiKeyError`다. 꺼진 연결이면 `ConnectionDisabledError`를 내고 보내지 않는다.
    사람이 켜겠다고 했을 때만 `enable`을 참으로 준다. 그러면 연결은 켜진 채로 남는다.

    결과의 `result`는 다섯 가지다. `ok`는 답을 받은 것, `wrong`은 서비스가 이 키를 쓸 수 없다고
    답한 것, `needs_approval`은 활용신청이나 IP 등록이 남았을 때 오는 답을 받은 것이다. 키가 틀렸을
    때도 같은 답을 하는 서비스가 있어 `message`에 까닭을 적는다. `unreachable`은 연결하지 못했거나
    뜻밖의 답이 와서, `limited`는 요청 한도에 닿아서 확인하지 못한 것이다.
    """
    connection = _shown(name)
    if connection.key_from is not None:
        home = get_connection(connection.key_from)
        raise ValueError(
            f"{connection.title} 연결은 {home.title}의 "
            f"{with_particle(home.key_label, '을를')} 함께 씁니다. "
            f"{home.name} 연결로 확인하세요."
        )
    if connection.key_env is None:
        raise ValueError(f"{connection.title} 연결에는 API 키가 필요 없습니다.")
    given = KeyStore(audit=audit).require(name) if value is None else value
    try:
        key = read_key(name, given).secret
    except ValueError as exc:
        return _result(connection, "wrong", str(exc))
    connections = ConnectionStore(audit=audit)
    if enable:
        connections.enable(name)
    send = Outbound(name, store=connections, audit=audit, retry=False)
    return _ask(connection, CHECKS[name], key, send)


def unlock_keys(*, audit: AuditLog | None = None) -> list[ConnectionInfo]:
    """맥의 창을 띄워 키체인의 키를 읽어도 된다는 허락을 받고, `list_connections`와 같은 것을 준다.

    사람이 창에 답할 때까지 기다리고, 그동안 다른 스레드도 키를 읽지 못하고 기다린다. 허락받지
    못했거나 이번 한 번만 허락받았으면 `KeyLockedError`다. 맥이 아니면 창 없이 목록만 준다.
    """
    KeyStore(audit=audit).allow()
    return list_connections(audit=audit)


@dataclass(frozen=True)
class Check:
    """연결 하나의 키를 확인하는 방법.

    `request`는 키와 출구를 받아 가벼운 요청을 한 번 보낸다. `what`은 그때 받는 것의 이름이다.
    `wrong`과 `approval`은 서비스의 오류 코드마다 오류 글에 있어야 하는 조각이고, 빈 조각은 코드만
    본다. 맞는 키로도 올 수 있는 답은 `wrong`에 넣지 않는다. `approval_help`는 그때 할 일이다.
    `separate`가 참이면 API마다 따로 신청하는 서비스다.
    """

    what: str
    request: Callable[[str, Outbound], object]
    wrong: Mapping[str, str] = field(default_factory=dict)
    approval: Mapping[str, str] = field(default_factory=dict)
    approval_help: str = ""
    separate: bool = False


def _codes(*codes: str) -> dict[str, str]:
    """글은 보지 않고 코드만 보는 답들."""
    return dict.fromkeys(codes, "")


def _forecast(key: str, send: Outbound) -> object:
    """어제 새벽 5시에 발표한 서울의 단기예보 한 줄."""
    yesterday = datetime.now(_KOREA) - timedelta(days=1)
    place = {"base_date": f"{yesterday:%Y%m%d}", "base_time": "0500", "nx": "60", "ny": "127"}
    client = data_go_kr.DataGoKrClient(key, transport=send, timeout=_TIMEOUT)
    return client.get_items(
        kma_forecast.SERVICE_PATH, place, data_type="JSON", num_of_rows=1, max_pages=1
    )


def _sunday_documents(key: str, send: Outbound) -> object:
    """지난 일요일의 서류 목록. 일요일에는 서류를 받지 않아서 목록이 거의 비어 있다."""
    today = datetime.now(timezone.utc).date()
    sunday = today - timedelta(days=today.isoweekday())
    client = edinet.EdinetClient(key, transport=send, timeout=_TIMEOUT)
    return client.documents(sunday.isoformat())


#: 키가 필요한 연결마다 키를 확인하는 방법.
CHECKS: Mapping[str, Check] = {
    "data.go.kr": Check(
        "기상청 단기예보",
        _forecast,
        wrong=_codes("31"),
        # 활용신청을 하지 않은 데이터에도 "등록되지 않은 서비스키"(30)라고 답한다.
        approval=_codes("20", "29", "30", "32", "401", "403"),
        approval_help="키가 틀렸거나, 기상청 단기예보의 활용신청이 아직 승인되지 않았거나, "
        "승인된 지 얼마 되지 않은 것입니다.",
        separate=True,
    ),
    "ecos": Check(
        "100대 통계지표",
        lambda key, send: ecos.EcosClient(
            key, transport=send, timeout=_TIMEOUT
        ).key_statistic_list(),
        wrong=_codes("INFO-100"),
    ),
    "edinet": Check("하루치 서류 목록", _sunday_documents, wrong=_codes("401")),
    "finlife": Check(
        "은행 목록",
        lambda key, send: finlife.FinlifeClient(key, transport=send, timeout=_TIMEOUT).search(
            "companySearch", "020000"
        ),
        wrong=_codes("010", "011", "012", "013"),
        approval=_codes("021"),
        approval_help="이 컴퓨터의 IP로는 쓸 수 없는 키입니다.",
    ),
    "fred": Check(
        "미국 GNP 통계",
        lambda key, send: fred.FredClient(key, transport=send, timeout=_TIMEOUT).observations(
            "GNPCA", start="2020-01-01", end="2020-12-31"
        ),
        # 다른 조건이 틀려도 400이라서 글에 키의 이름이 있는지 본다.
        wrong={"400": fred.KEY_PARAM},
    ),
    "kosis": Check(
        "통계 목록",
        lambda key, send: kosis.KosisClient(key, transport=send, timeout=_TIMEOUT).statistics_list(
            "MT_ZTITLE", ""
        ),
        wrong=_codes("10", "11", "12"),
        approval=_codes("42"),
        approval_help="KOSIS가 이 IP나 인증키의 이용을 제한했습니다. KOSIS에 문의하세요.",
    ),
    "krx": Check(
        "KRX 지수",
        lambda key, send: krx.KrxClient(key, transport=send, timeout=_TIMEOUT).daily(
            "idx/krx_dd_trd", "20240102"
        ),
        wrong={krx.CODE_UNAUTHORIZED: "Unauthorized Key"},
        approval=_codes(krx.CODE_UNAUTHORIZED),
        approval_help="KRX 시리즈 일별시세정보 API를 쓸 수 있게 활용신청이 승인되지 않았습니다.",
        separate=True,
    ),
    "law": Check(
        "법령 목록",
        lambda key, send: law_go_kr.LawClient(key, transport=send, timeout=_TIMEOUT).search(
            "law", display=1, max_rows=1
        ),
        # 틀린 OC와 등록하지 않은 IP에 같은 글로 답한다.
        approval=_codes(law_go_kr.ACCESS_DENIED),
        approval_help="OC가 틀렸거나, 활용신청이 승인되지 않았거나, 이 컴퓨터의 IP를 등록하지 않은 "
        "것입니다.",
    ),
    "opendart": Check(
        "기업 개황",
        lambda key, send: opendart.OpenDartClient(key, transport=send, timeout=_TIMEOUT).company(
            "00126380"
        ),
        wrong=_codes("010", "011", "901"),
        approval=_codes("012"),
        approval_help="이 컴퓨터의 IP로는 쓸 수 없는 키입니다.",
    ),
    "openfiscal": Check(
        "국가채무",
        lambda key, send: openfiscal.OpenFiscalClient(key, transport=send, timeout=_TIMEOUT).rows(
            openfiscal.NATIONAL_DEBT, OJ_YY="2023"
        ),
        wrong=_codes("ERROR-290", "INFO-300"),
    ),
    "sec": Check(
        "공시한 값",
        lambda key, send: sec.SecClient(key, transport=send, timeout=_TIMEOUT).facts(
            "320193", "dei/EntityPublicFloat"
        ),
    ),
}


def _ask(connection: Connection, check: Check, key: str, send: Outbound) -> KeyCheck:
    """요청을 한 번 보내고, 온 답으로 결과를 정한다."""
    title = connection.title
    try:
        check.request(key, send)
    except RequestLimitReached as exc:
        return _result(connection, "limited", str(exc), exc.retry_at)
    except ApiLimitExceeded as exc:
        text = f"{title}의 요청 한도를 넘어서 확인하지 못했습니다. {_reply(exc)}"
        return _result(connection, "limited", text, exc.retry_at)
    except ApiError as exc:
        return _judge(connection, check, exc)
    except ApiConnectionError as exc:
        # 주소는 옮기지 않는다. 인증서를 확인하지 못한 오류면 둘째 줄에 할 일이 있다.
        help_text = str(exc).partition("\n")[2]
        text = f"{title}에 연결하지 못했습니다({exc.cause or type(exc).__name__}). {help_text}"
        return _result(connection, "unreachable", text)
    except (ApiResponseTooLargeError, BROKEN_REPLY) as exc:
        text = f"{title}의 응답을 끝까지 받지 못했습니다({type(exc).__name__})."
        return _result(connection, "unreachable", text)
    text = f"{title}에서 {with_particle(check.what, '을를')} 받았습니다."
    if check.separate:
        text += " 다른 API는 저마다 활용신청을 해야 쓸 수 있습니다."
    return _result(connection, "ok", text)


def _judge(connection: Connection, check: Check, error: ApiError) -> KeyCheck:
    """서비스가 보낸 오류가 키의 문제인지, 승인의 문제인지, 알 수 없는지 가른다."""
    if _matches(check.wrong, error):
        label = with_particle(connection.key_label, "을를")
        text = f"{connection.title}에서 이 {label} 쓸 수 없다고 답했습니다. {_reply(error)}"
        return _result(connection, "wrong", text)
    if _matches(check.approval, error):
        return _result(connection, "needs_approval", f"{check.approval_help} {_reply(error)}")
    text = f"{connection.title}에서 뜻밖의 답이 와서 확인하지 못했습니다. {_reply(error)}"
    return _result(connection, "unreachable", text)


def _matches(answers: Mapping[str, str], error: ApiError) -> bool:
    """오류의 코드가 있고, 그 코드에 정한 조각이 글에 있는지."""
    piece = answers.get(error.code)
    return piece is not None and piece in error.message


def _reply(error: ApiError) -> str:
    """서비스가 보낸 글과 코드. 글은 한 줄로 이어 앞부분만 옮긴다."""
    # 줄바꿈을 `\n` 두 글자로 보내는 서비스가 있다.
    text = " ".join(error.message.replace("\\n", " ").split())
    return f"받은 답: {text[:_MAX_TEXT]} [{error.code[:_MAX_TEXT]}]"


def _result(
    connection: Connection, result: Result, message: str, retry_at: datetime | None = None
) -> KeyCheck:
    """돌려줄 사전을 만든다. 글은 한 줄로 잇는다."""
    return {
        "connection": connection.name,
        "result": result,
        "message": " ".join(message.split()),
        "signup_url": connection.signup_url,
        "retry_at": None if retry_at is None else retry_at.isoformat(),
    }


def _describe(
    connection: Connection, keys: KeyStore, connections: ConnectionStore
) -> ConnectionInfo:
    """연결 하나와 그 키의 상태를 사전으로 만든다."""
    needs_key = connection.key_env is not None
    state, found = _key_state(connection, keys) if needs_key else (None, None)
    details = KeyDetails() if found is None else found.details
    return {
        "connection": connection.name,
        "title": connection.title,
        "enabled": connections.is_enabled(connection.name),
        "key_label": connection.key_label,
        "needs_key": needs_key,
        "shares_key_with": connection.key_from,
        "key": state,
        "stored_in": None if found is None else found.source,
        "issued_on": None if details.issued_on is None else details.issued_on.isoformat(),
        "expires_on": None if details.expires_on is None else details.expires_on.isoformat(),
        "days_left": details.days_left,
        "signup_url": connection.signup_url,
        "signup_note": connection.signup_note,
        "terms": connection.terms,
    }


def _key_state(connection: Connection, keys: KeyStore) -> tuple[KeyState, FoundKey | None]:
    """키의 상태와 찾은 키. 읽지 못한 까닭의 글은 옮기지 않는다."""
    try:
        found = keys.find(connection.name)
    except KeyLockedError:
        return "locked", None
    except KeyStoreError:
        return "unreadable", None
    return ("missing" if found is None else "saved"), found


def _shown(name: str) -> Connection:
    """이 모듈이 다루는 연결을 찾는다. 목록에 없거나 `db`면 `ValueError`."""
    connection = get_connection(name)
    if name == DATABASE:
        raise ValueError(f"{connection.title} 연결은 터미널에서 정해야 합니다.")
    return connection


def _day(given: date | str | None) -> date | None:
    """날짜나 `2028-12-31` 모양의 글을 날짜로 바꾼다. 빈 글자는 모르는 것이다."""
    if given is None or isinstance(given, date):
        return given
    if not given.strip():
        return None
    try:
        return date.fromisoformat(given.strip())
    except ValueError:
        raise ValueError("날짜는 2028-12-31 모양으로 적어야 합니다.") from None
