"""연결 — 요청을 보낼 수 있는 외부 서비스의 목록과, 켜고 끈 상태."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from automaticrest.audit import AuditLog, AuditLogError
from automaticrest.collect.client import MASK, ApiKey, CollectError
from automaticrest.collect.presets import (
    data_go_kr,
    ecos,
    edinet,
    finlife,
    fred,
    kosis,
    krx,
    law_go_kr,
    opendart,
    openfiscal,
    sec,
    twse,
    worldbank,
)
from automaticrest.files import write_private
from automaticrest.settings import config_dir

#: 모은 데이터를 보낼 데이터베이스 서버의 연결 이름.
DATABASE = "db"
#: 이 PC를 가리키는 호스트. 암호화하지 않는 http는 여기로만 보낸다.
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
#: 주소에서 받는 호스트와 포트의 모양.
_NETLOC = re.compile(r"(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[0-9]{1,5})?", re.ASCII)


class AddressError(CollectError):
    """사용자가 정한 주소를 읽지 못했을 때."""


@dataclass(frozen=True)
class Limits:
    """정해진 시간 안에 보낼 수 있는 요청의 수. `None`이면 그 단위로는 세지 않는다.

    하루는 지난 24시간으로 센다. `korean_day`가 참이면 한국 시간 0시부터 24시까지로 센다.
    """

    second: int | None = None
    minute: int | None = None
    hour: int | None = None
    day: int | None = None
    korean_day: bool = False


#: 서비스가 초당 한도를 알려 주지 않을 때 쓰는 수.
_PER_SECOND = 1
#: 키를 쓸 수 있는 기간을 확인하지 못한 서비스에서 보여 주는 말.
_KEY_LIFE = "키를 받은 사이트에서 날짜를 확인하세요."
_EDINET_TERMS = (
    "상업적으로도 쓸 수 있고, 출처(EDINET 사이트의 주소와 PDL1.0)를 표시해야 합니다. "
    "고치거나 가공해서 쓰면 그 사실도 적어야 합니다."
)
_SEC_SIGNUP = "신청할 것이 없습니다. 요청을 보내는 사람의 이메일 주소를 넣습니다."
_SEC_TERMS = (
    "자동으로 보내는 요청에는 연락처를 밝혀야 해서, 넣은 이메일을 요청마다 SEC에 보냅니다. "
    "받은 정보는 허락 없이 복제하고 나눠 줄 수 있고, 출처는 SEC로 적습니다."
)


@dataclass(frozen=True)
class Connection:
    """외부 서비스 하나. 이 연결로는 `host`에만 요청을 보낸다.

    API 키를 주소에 싣는 서비스는 그 자리를 적어 둔다. 조건에 실으면 `key_param`이 그 이름이고,
    경로에 실으면 `key_segment`가 경로를 `/`로 나눈 조각의 번호다(맨 앞의 빈 조각이 0번).

    `key_env`는 키를 읽는 환경 변수이고, 없으면 키가 필요 없는 서비스다. `client`는 키를 받아
    프리셋의 클라이언트를 만들며, 키의 모양이 틀리면 `ValueError`를 낸다. `key_hidden`이 참이면
    키의 끝 4자리도 보여 주지 않는다. 키 대신 연락처를 받는 서비스면 `key_label`에 그 이름을
    적고, 키와 똑같이 보관하고 가린다. 다른 연결의 키를 함께 쓰면 `key_from`이 그 연결의
    이름이고, 키는 그쪽에 하나만 보관한다. `key_life`는 키를 쓸 수 있는 기간이고, 비어 있으면
    만료되지 않는다. `signup_url`은 키를 신청하는 페이지이고 `signup_note`는 신청할 때 알아야 할
    것 한 줄이다. `terms`는 모으기 전에 알아야 할 이용 조건이다.

    `limits`는 서비스가 정한 요청 한도다. 한도를 API마다 따로 세는 서비스면 `api_segments`가
    API 하나를 가리키는 경로 조각의 수이고, 0이면 연결 전체를 함께 센다. 같은 서비스가 받는 요청을
    한도로 합쳐 세는 연결이면 `counted_with`가 그 연결의 이름이고, 횟수는 그쪽으로 모아서 센다.

    사용자가 주소를 정하는 연결이면 `address`가 정하기 전의 주소다. 이때 요청을 보내는 곳은
    `host`가 아니라 `ConnectionStore.address`가 알려 준다.
    """

    name: str
    title: str
    host: str
    key_param: str | None = None
    key_segment: int | None = None
    key_env: str | None = None
    client: Callable[[str], object] | None = None
    key_hidden: bool = False
    key_label: str = "API 키"
    key_from: str | None = None
    key_life: str = _KEY_LIFE
    signup_url: str | None = None
    signup_note: str = ""
    terms: str = ""
    limits: Limits = Limits(second=_PER_SECOND)
    api_segments: int = 0
    counted_with: str | None = None
    address: str | None = None

    def masked(self, key: ApiKey) -> str:
        """키를 화면에 보여 줄 모양 — 끝 4자리나 `****`."""
        return MASK if self.key_hidden else key.masked()

    def counted_as(self, path: str) -> str:
        """요청 횟수를 함께 셀 이름.

        다른 연결과 합쳐 세는 연결이면 그 이름을 돌려준다. API마다 따로 세는 서비스면
        경로의 앞부분을 붙인다.
        """
        if self.counted_with is not None:
            return self.counted_with
        return "/".join([self.name, *path.split("/")[1 : self.api_segments + 1]])


def _connection(
    name: str,
    title: str,
    base_url: str,
    *,
    key_param: str | None = None,
    key_segment: int | None = None,
    key_env: str | None = None,
    client: Callable[[str], object] | None = None,
    key_hidden: bool = False,
    key_label: str = "API 키",
    key_from: str | None = None,
    key_life: str = _KEY_LIFE,
    signup_url: str | None = None,
    signup_note: str = "",
    terms: str = "",
    limits: Limits = Limits(second=_PER_SECOND),
    api_segments: int = 0,
    counted_with: str | None = None,
) -> Connection:
    """프리셋의 기본 주소에서 호스트를 꺼내 연결을 만든다."""
    return Connection(
        name,
        title,
        urllib.parse.urlsplit(base_url).netloc,
        key_param,
        key_segment,
        key_env,
        client,
        key_hidden,
        key_label,
        key_from,
        key_life,
        signup_url,
        signup_note,
        terms,
        limits,
        api_segments,
        counted_with,
    )


#: 연결 이름(프리셋의 `SERVICE`)으로 찾는 전체 목록.
CONNECTIONS: Mapping[str, Connection] = {
    connection.name: connection
    for connection in (
        _connection(
            data_go_kr.SERVICE,
            "공공데이터포털",
            data_go_kr.BASE_URL,
            key_param=data_go_kr.KEY_PARAM,
            key_env=data_go_kr.KEY_ENV_VAR,
            client=data_go_kr.DataGoKrClient,
            signup_url="https://www.data.go.kr/data/15084084/openapi.do",
            signup_note="회원가입한 뒤 쓸 데이터마다 활용신청을 해야 합니다. "
            "이 주소는 기상청 단기예보이고, 아파트 실거래가는 따로 신청합니다.",
            terms="데이터마다 이용허락범위가 다릅니다. 기상청 단기예보는 출처를 표시해야 합니다.",
            # 개발계정의 하루 한도. /<기관>/<API>/<기능>에서 앞의 둘이 API 하나다.
            limits=Limits(second=_PER_SECOND, day=10_000),
            api_segments=2,
        ),
        # /api/<서비스>/<키>/json/kr/…
        _connection(
            ecos.SERVICE,
            "한국은행 ECOS",
            ecos.BASE_URL,
            key_segment=3,
            key_env=ecos.KEY_ENV_VAR,
            client=ecos.EcosClient,
            key_life="받은 날부터 2년이고, 끝나기 전에 신청하면 2년씩 늘어납니다.",
            signup_url="https://ecos.bok.or.kr/api/#/AuthKeyApply",
            signup_note="약관에 동의하고 이름과 이메일 주소를 적어 신청합니다.",
            terms="출처를 표시해야 합니다. 한국은행이 아닌 기관이 만든 통계는 상업적으로 쓰려면 "
            "그 기관의 승인을 받아야 합니다.",
        ),
        _connection(
            edinet.SERVICE,
            "일본 EDINET",
            edinet.BASE_URL,
            key_param=edinet.KEY_PARAM,
            key_env=edinet.KEY_ENV_VAR,
            client=edinet.EdinetClient,
            signup_url="https://api.edinet-fsa.go.jp/api/auth/index.aspx?mode=1",
            signup_note="이메일과 전화번호를 인증해 계정을 만들면 받습니다. 화면은 일본어입니다.",
            terms=_EDINET_TERMS,
        ),
        # 기업 목록은 다른 호스트에 있고 키 없이 받는다.
        _connection(
            edinet.CODES_SERVICE,
            "일본 EDINET 기업 목록",
            edinet.CODES_URL,
            terms=_EDINET_TERMS,
        ),
        _connection(
            finlife.SERVICE,
            "금융감독원 금융상품 비교공시",
            finlife.BASE_URL,
            key_param=finlife.KEY_PARAM,
            key_env=finlife.KEY_ENV_VAR,
            client=finlife.FinlifeClient,
            key_life="12개월 동안 쓰지 않으면 지워집니다.",
            signup_url="https://finlife.fss.or.kr/finlife/api/finlifeApiKey/list.do?menuNo=700034",
            signup_note="약관에 동의하고 신청하면 금융감독원이 승인한 뒤에 쓸 수 있습니다.",
            terms="이용약관이 받은 정보를 복제하거나 저장하거나 전송하는 것을 금지합니다. "
            "모으기 전에 약관을 확인하세요.",
            # 개인의 하루 한도. 법인과 단체는 횟수를 제한하지 않는다.
            limits=Limits(second=_PER_SECOND, day=10_000),
        ),
        _connection(
            fred.SERVICE,
            "FRED",
            fred.BASE_URL,
            key_param=fred.KEY_PARAM,
            key_env=fred.KEY_ENV_VAR,
            client=fred.FredClient,
            signup_url="https://fredaccount.stlouisfed.org/apikeys",
            signup_note="계정을 만들어 로그인한 뒤 신청합니다. 화면은 영어입니다.",
            terms="이용약관이 받은 데이터를 저장하거나 데이터베이스에 넣는 것을 제한합니다. "
            "모으기 전에 약관을 확인하세요.",
            limits=Limits(second=_PER_SECOND, minute=120),
        ),
        _connection(
            kosis.SERVICE,
            "KOSIS",
            kosis.BASE_URL,
            key_param=kosis.KEY_PARAM,
            key_env=kosis.KEY_ENV_VAR,
            client=kosis.KosisClient,
            key_life="승인받은 날부터 2년이고, 끝나기 한 달 전부터 마이페이지에서 늘립니다.",
            signup_url="https://kosis.kr/openapi/serviceUse/serviceUseUnityReg_01Detail.do",
            signup_note="회원가입하고 로그인한 뒤 활용신청을 합니다.",
            terms="출처를 표시해야 하고, 받은 그대로 제3자에게 유료로 제공할 수 없습니다.",
            limits=Limits(second=_PER_SECOND, minute=200),
        ),
        # 키를 요청 헤더로 보내므로 주소에는 키의 자리가 없다.
        _connection(
            krx.SERVICE,
            "KRX",
            krx.BASE_URL,
            key_env=krx.KEY_ENV_VAR,
            client=krx.KrxClient,
            key_life="1년이고, 신청해서 늘립니다.",
            signup_url="https://openapi.krx.co.kr/contents/OPP/MAIN/main/index.cmd",
            signup_note="2026년 12월 24일부터 새 인증키를 내주지 않고, 서비스는 2027년 1월 29일에 "
            "끝납니다. 이미 받은 키도 쓸 API마다 활용신청을 하고 승인을 받아야 합니다.",
            terms="비상업적인 목적으로만 쓸 수 있고, 제3자에게 제공할 수 없습니다. "
            "API마다 이용 승인을 받아야 합니다.",
            limits=Limits(second=_PER_SECOND, day=10_000, korean_day=True),
        ),
        _connection(
            law_go_kr.SERVICE,
            "국가법령정보",
            law_go_kr.BASE_URL,
            key_param=law_go_kr.KEY_PARAM,
            key_env=law_go_kr.KEY_ENV_VAR,
            client=law_go_kr.LawClient,
            key_hidden=True,
            signup_url="https://open.law.go.kr/LSO/usrJoin.do",
            signup_note="가입할 때 인증키(OC)를 직접 정하고, 요청을 보낼 컴퓨터의 IP나 도메인과 "
            "쓸 법령종류를 적어 활용신청을 합니다. 정한 OC를 넣습니다.",
            terms="출처를 표시해야 합니다. 요청을 보내는 IP나 도메인을 등록해야 합니다.",
        ),
        _connection(
            opendart.SERVICE,
            "OpenDART",
            opendart.BASE_URL,
            key_param=opendart.KEY_PARAM,
            key_env=opendart.KEY_ENV_VAR,
            client=opendart.OpenDartClient,
            signup_url="https://opendart.fss.or.kr/uss/umt/EgovMberInsertView.do",
            signup_note="이메일 주소로 신청합니다. 기업용으로 신청하면 사업자등록증도 내야 합니다.",
            # 분당 1,000회 이상이면 IP를 한 시간 막는다.
            limits=Limits(second=_PER_SECOND, minute=1_000, day=20_000),
        ),
        _connection(
            openfiscal.SERVICE,
            "열린재정",
            openfiscal.BASE_URL,
            key_param=openfiscal.KEY_PARAM,
            key_env=openfiscal.KEY_ENV_VAR,
            client=openfiscal.OpenFiscalClient,
            signup_url="https://www.openfiscaldata.go.kr/mo/ko/ds/UOPKODSA01",
            signup_note="페이지의 '인증키 발급' 탭에서 신청합니다.",
            terms="상업적으로도 쓸 수 있고, 출처(기획예산처 공공데이터)를 표시해야 합니다. "
            "데이터마다 페이지에 공공누리 제3유형(출처표시, 변경 금지)이 붙어 있을 수 있습니다. "
            "인증키는 다른 사람에게 주거나 함께 쓸 수 없습니다.",
            # API마다 하루에 보낼 수 있는 수. 경로의 첫 조각이 API 하나다.
            limits=Limits(second=_PER_SECOND, day=1_000),
            api_segments=1,
        ),
        # 키가 없는 서비스다. 연락처를 User-Agent에 실으므로 주소에는 자리가 없다.
        _connection(
            sec.SERVICE,
            "미국 SEC EDGAR",
            sec.BASE_URL,
            key_env=sec.CONTACT_ENV_VAR,
            client=sec.SecClient,
            key_hidden=True,
            key_label=sec.CONTACT_LABEL,
            key_life="",
            signup_note=_SEC_SIGNUP,
            terms=_SEC_TERMS,
            limits=Limits(second=9),
        ),
        # SEC는 두 주소에 보낸 요청을 합쳐서 센다. `sec`과 함께 세니 초당 9건의 90%만 모두 나간다.
        _connection(
            sec.WWW_SERVICE,
            "미국 SEC 기업 목록",
            sec.WWW_URL,
            key_env=sec.CONTACT_ENV_VAR,
            client=sec.SecClient,
            key_hidden=True,
            key_label=sec.CONTACT_LABEL,
            key_from=sec.SERVICE,
            key_life="",
            signup_note=_SEC_SIGNUP,
            terms=_SEC_TERMS,
            limits=Limits(second=9),
            counted_with=sec.SERVICE,
        ),
        _connection(
            twse.SERVICE,
            "대만 증권거래소",
            twse.BASE_URL,
            terms="상업적으로도 쓸 수 있고, 출처(대만 증권거래소와 정부자료개방 이용허락 1.0)를 "
            "표시해야 합니다.",
        ),
        _connection(
            worldbank.SERVICE,
            "세계은행",
            worldbank.BASE_URL,
            terms="기본 이용허락은 CC BY 4.0이고, 출처를 표시해야 합니다.",
        ),
        # 데이터를 받아 오는 곳이 아니라 모은 데이터를 보내는 곳이다. 토큰은 헤더로 보낸다.
        Connection(
            DATABASE,
            "데이터베이스",
            "localhost:8710",
            key_env="AUTOMATICREST_DB_TOKEN",
            client=ApiKey,
            key_label="토큰",
            key_life="토큰을 발급한 서버에서 날짜를 확인하세요.",
            signup_note="데이터를 받을 서버의 화면에서 토큰을 발급합니다.",
            limits=Limits(minute=60, day=10_000),
            address="http://localhost:8710",
        ),
    )
}


def get_connection(name: str) -> Connection:
    """이름으로 연결을 찾는다. 목록에 없으면 `ValueError`."""
    connection = CONNECTIONS.get(name)
    if connection is None:
        raise ValueError(f"연결 이름은 {', '.join(CONNECTIONS)} 중 하나여야 합니다: {name!r}")
    return connection


def get_key_connection(name: str) -> Connection:
    """이 연결의 키를 보관하는 연결. 다른 연결의 키를 함께 쓰지 않으면 자기 자신이다."""
    connection = get_connection(name)
    return connection if connection.key_from is None else get_connection(connection.key_from)


def with_particle(word: str, pair: str) -> str:
    """낱말 뒤에 조사를 붙인다. `pair`는 "을를"처럼 받침이 있을 때와 없을 때의 조사다."""
    code = ord(word[-1]) - ord("가")
    has_final = 0 <= code < 11172 and code % 28 > 0
    return word + (pair[0] if has_final else pair[1])


def check_address(text: str) -> str:
    """데이터베이스 서버의 주소를 `https://호스트:포트` 모양으로 맞춘다. 틀리면 `ValueError`.

    암호화하지 않는 http는 이 PC의 주소로만 받는다.
    """
    value = text.strip().lower()
    try:
        parts = urllib.parse.urlsplit(value)
        _ = parts.port
    except ValueError:
        raise ValueError("주소의 모양이 틀렸습니다. 예: http://localhost:8710") from None
    if (
        parts.scheme not in ("http", "https")
        or _NETLOC.fullmatch(parts.netloc) is None
        or value.removesuffix("/") != f"{parts.scheme}://{parts.netloc}"
    ):
        raise ValueError(
            "주소는 http나 https로 시작하고, 호스트와 포트만 적어야 합니다. "
            "예: http://localhost:8710"
        )
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise ValueError(
            "http 주소는 이 PC(localhost)에만 쓸 수 있습니다. 다른 컴퓨터로는 https로 보내세요."
        )
    return f"{parts.scheme}://{parts.netloc}"


class ConnectionStore:
    """연결을 켜고 끈 상태를 설정 폴더에 둔다.

    켠 연결마다 빈 파일 하나가 있고, 파일이 없으면 꺼진 것이다. 그래서 설치 직후에는 모든
    연결이 꺼져 있다. 파일을 열지 않고 있는지만 보므로, 수집하는 도중에도 끌 수 있다.
    켜고 끈 일은 감사 로그에 남긴다. 사용자가 정한 주소도 같은 폴더에 둔다.
    """

    def __init__(self, folder: Path | None = None, *, audit: AuditLog | None = None) -> None:
        """상태를 두는 폴더(주지 않으면 설정 폴더 아래의 `connections`)와 감사 로그를 정한다."""
        self._folder = config_dir() / "connections" if folder is None else folder
        self._audit = AuditLog() if audit is None else audit

    def is_enabled(self, name: str) -> bool:
        """켜져 있는지 지금 상태를 읽는다. 읽을 수 없으면 꺼진 것으로 본다."""
        path = self._path(name)
        try:
            return path.is_file()
        except OSError:
            return False

    def enable(self, name: str) -> None:
        """연결을 켠다. 이미 켜져 있으면 그대로 둔다. 기록을 남기지 못하면 켜지 않는다."""
        path = self._path(name)
        if self.is_enabled(name):
            return
        self._audit.connection_change("enable", "changing", name)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        except OSError:
            self._audit.connection_change("enable", "failed", name)
            raise
        try:
            self._audit.connection_change("enable", "changed", name)
        except AuditLogError:
            path.unlink(missing_ok=True)
            raise

    def disable(self, name: str) -> None:
        """연결을 끈다. 이미 꺼져 있으면 그대로 둔다. 기록은 끈 뒤에 남긴다."""
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            return
        self._audit.connection_change("disable", "changed", name)

    def address(self, name: str) -> str:
        """요청을 보내는 주소(`https://호스트`). 사용자가 정한 주소가 있으면 그것이다."""
        connection = get_connection(name)
        if connection.address is None:
            return f"https://{connection.host}"
        path = self._address_path(connection)
        try:
            return check_address(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return connection.address
        except (OSError, ValueError) as exc:
            raise AddressError(
                f"{connection.title}의 주소를 읽지 못했습니다({type(exc).__name__}): {path}. "
                f"automaticrest {connection.name} address 명령으로 다시 정하세요."
            ) from None

    def host(self, name: str) -> str:
        """요청을 보내는 호스트와 포트."""
        return urllib.parse.urlsplit(self.address(name)).netloc

    def move(self, name: str, address: str) -> str:
        """연결의 주소를 바꾸고, 정한 주소를 돌려준다. 바꿀 수 없는 연결이면 `ValueError`다.

        켜져 있던 연결은 먼저 끈다. 사람이 새 주소를 보고 다시 켜야 그리로 보낸다.
        """
        connection = get_connection(name)
        if connection.address is None:
            raise ValueError(f"{connection.title} 연결의 주소는 바꿀 수 없습니다.")
        checked = check_address(address)
        with suppress(AddressError):
            if self.address(name) == checked:
                return checked
        path = self._address_path(connection)
        self.disable(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_private(path, f"{checked}\n")
        return checked

    def _path(self, name: str) -> Path:
        """연결 하나의 상태 파일 경로. 목록에 있는 이름만 받는다."""
        return self._folder / f"{get_connection(name).name}.enabled"

    def _address_path(self, connection: Connection) -> Path:
        """사용자가 정한 주소를 담는 파일의 경로."""
        return self._folder / f"{connection.name}.address"
