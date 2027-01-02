# AutomaticREST

외부 API에서 데이터를 가져와 저장하는 파이썬 패키지입니다. 명령으로도, 파이썬에서도 쓸 수 있습니다. 지금은 개발 초기이고, 아직 배포한 버전이 없습니다.

## 설치

Python 3.10 이상이 필요합니다. 아직 배포한 버전이 없으므로 GitHub `main` 브랜치에 있는 지금 코드를 설치합니다. 함께 설치되는 다른 패키지는 없습니다.

명령만 쓰려면 [uv](https://docs.astral.sh/uv/)로 설치합니다.

```bash
uv tool install https://github.com/bullbearbull/AutomaticREST/archive/refs/heads/main.tar.gz
```

`automaticrest` 명령을 찾을 수 없다고 나오면 `uv tool update-shell`을 실행하고 터미널을 새로 엽니다.

uv가 없거나 파이썬 코드에서도 쓰려면 가상 환경에 pip으로 설치합니다. 명령은 가상 환경을 켠 터미널에서만 됩니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install https://github.com/bullbearbull/AutomaticREST/archive/refs/heads/main.tar.gz
```

Windows에서는 앞의 두 줄을 `py -m venv .venv`와 `.venv\Scripts\activate`로 바꿉니다.

설치한 뒤 `automaticrest dataset list`를 실행하면 모을 수 있는 데이터셋이 나옵니다. 이 명령은 외부로 요청을 보내지 않습니다.

### 새 코드로 바꾸기

같은 명령을 다시 실행하면 이미 설치되어 있다고 보고 바꾸지 않습니다. 설치한 방법에 맞춰 옵션을 더합니다. 모은 데이터와 키는 [설정 폴더](#설정-폴더)에 따로 있어서 그대로 남습니다.

```bash
uv tool install --reinstall https://github.com/bullbearbull/AutomaticREST/archive/refs/heads/main.tar.gz
python -m pip install --force-reinstall https://github.com/bullbearbull/AutomaticREST/archive/refs/heads/main.tar.gz
```

### 인터넷이 막힌 PC에 설치하기

인터넷이 되는 PC에서 설치 파일을 하나 만들어 옮깁니다. 두 PC의 운영체제가 달라도 됩니다.

1. 인터넷이 되는 PC에서 설치 파일을 만듭니다. 지금 폴더에 `automaticrest-0.1.0.dev0-py3-none-any.whl`(약 150KB)이 생깁니다. pip이 없고 uv만 있으면 `python3 -m pip` 대신 `uvx pip`을 씁니다.

   ```bash
   python3 -m pip wheel https://github.com/bullbearbull/AutomaticREST/archive/refs/heads/main.tar.gz
   ```

   Windows에서는 `python3`이 없는 일이 많으므로 같은 명령을 `py -m pip wheel`로 실행합니다.

2. 그 파일을 막힌 PC로 옮기고, 파일이 있는 폴더에서 설치합니다. 이 PC에도 Python 3.10 이상이 있어야 합니다. uv를 쓰면 첫 줄, 위와 같은 가상 환경에서 pip을 쓰면 둘째 줄입니다.

   ```bash
   uv tool install ./automaticrest-0.1.0.dev0-py3-none-any.whl
   python -m pip install ./automaticrest-0.1.0.dev0-py3-none-any.whl
   ```

   버전 번호가 같은 파일로 바꿀 때 pip은 `--force-reinstall`을 더해야 설치가 진행됩니다. uv는 첫 줄을 다시 실행하면 바뀝니다.

GitHub에서 받은 소스 압축 파일을 그대로 옮기면 설치되지 않습니다. 설치하는 도중에 인터넷에서 빌드 도구를 받기 때문입니다. 설치한 뒤에 데이터를 모으려면 그 서비스에 연결할 수 있어야 합니다.

## 시작하기

세계은행은 API 키 없이 쓸 수 있습니다. 인구를 모아 CSV로 내보내면 이렇습니다.

```bash
automaticrest connection enable worldbank
automaticrest collect worldbank_data --indicators SP.POP.TOTL --countries KOR --date 2015:2024
automaticrest data export worldbank_data out/population.csv
```

키가 필요한 서비스는 [키를 한 번 넣은 뒤](#api-키) 같은 방법으로 씁니다.

```bash
automaticrest key set ecos
automaticrest connection enable ecos
automaticrest collect ecos_key_statistic
```

## 지원하는 API

| 서비스 | 연결 이름 | 모으는 것 | 키 환경 변수 |
| -- | -- | -- | -- |
| [공공데이터포털](https://www.data.go.kr) | `data.go.kr` | 아파트 매매 실거래가, 기상청 단기예보 | `AUTOMATICREST_DATA_GO_KR_API_KEY` |
| [한국은행 ECOS](https://ecos.bok.or.kr) | `ecos` | 경제통계 | `AUTOMATICREST_ECOS_API_KEY` |
| [일본 EDINET](https://disclosure2.edinet-fsa.go.jp/weee0010.aspx) | `edinet` | 일본 공시 서류의 목록, 서류에 든 재무제표의 값 | `AUTOMATICREST_EDINET_API_KEY` |
| [일본 EDINET 기업 목록](https://disclosure2.edinet-fsa.go.jp/weee0010.aspx) | `edinet_dl` | 서류를 내는 회사의 이름, EDINET 코드, 증권 코드, 업종 | 필요 없음 |
| [금융감독원 금융상품 비교공시](https://finlife.fss.or.kr) | `finlife` | 금융상품 | `AUTOMATICREST_FINLIFE_AUTH_KEY` |
| [FRED](https://fred.stlouisfed.org) | `fred` | 미국 경제 지표 | `AUTOMATICREST_FRED_API_KEY` |
| [KOSIS](https://kosis.kr) | `kosis` | 국가통계 | `AUTOMATICREST_KOSIS_API_KEY` |
| [KRX](https://openapi.krx.co.kr) | `krx` | 한국거래소 시세와 지수 등 31종 | `AUTOMATICREST_KRX_AUTH_KEY` |
| [국가법령정보](https://open.law.go.kr) | `law` | 법령, 판례, 행정규칙, 자치법규, 법령해석례 목록, 법령의 현재 전문 | `AUTOMATICREST_LAW_OC` |
| [OpenDART](https://opendart.fss.or.kr) | `opendart` | 기업 개황, 공시 목록, 재무제표, [재무제표 원본 파일](#공시-원본-받기) | `AUTOMATICREST_OPENDART_API_KEY` |
| [열린재정](https://www.openfiscaldata.go.kr/mo/ko/ds/UOPKODSA01) | `openfiscal` | 재정수입구조, 국세수입, 세부사업 예산, 월별 지출집행, 국가채무, 국유재산 | `AUTOMATICREST_OPENFISCAL_API_KEY` |
| [미국 SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | `sec` | 미국 회사 정보, 공시 목록, 재무제표의 값(XBRL), [재무제표 원본 파일](#공시-원본-받기) | `AUTOMATICREST_SEC_CONTACT`([연락처](#sec에-알리는-연락처)) |
| [미국 SEC 기업 목록](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) | `sec_www` | 종목 기호가 있는 회사의 이름, 종목 기호, 거래소, CIK 번호, 재무제표 원본 파일 | `sec`과 같음 |
| [대만 증권거래소](https://openapi.twse.com.tw) | `twse` | 대만 상장사 목록, 재무제표, 월 매출, 중대 공시 | 필요 없음 |
| [세계은행](https://data.worldbank.org) | `worldbank` | 나라별 지표 | 필요 없음 |

### 이용 조건

데이터를 쓸 때는 서비스마다 정한 조건을 따라야 합니다. 모으기 전에 확인하세요. 아래는 2026년 12월에 확인한 것 가운데 눈에 띄는 것입니다.

* [KRX](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp): 비상업적인 목적으로만 쓸 수 있고, 받은 정보를 제3자에게 제공할 수 없습니다. API마다 이용 승인을 받아야 합니다.
* [FRED](https://fred.stlouisfed.org/legal/): API로 받은 데이터를 저장하거나 데이터베이스에 넣는 것을 제한합니다.
* [금융감독원 금융상품 비교공시](https://finlife.fss.or.kr/finlife/api/finlifeApiKey/list.do?menuNo=700034): 받은 정보를 복제하거나 저장하거나 전송하는 것을 금지합니다.
* [KOSIS](https://kosis.kr/serviceInfo/applicationClause.do): 출처를 표시해야 하고, 받은 그대로 제3자에게 유료로 제공할 수 없습니다.
* [한국은행 ECOS](https://ecos.bok.or.kr) (첫 화면 아래의 통계정보이용지침): 출처를 표시해야 합니다. 한국은행이 아닌 기관이 만든 통계는 상업적으로 쓰려면 그 기관의 승인을 받아야 합니다.
* [국가법령정보](https://open.law.go.kr/LSO/information/guide.do): 출처를 표시해야 합니다. 요청을 보내는 IP나 도메인을 등록해야 합니다.
* 열린재정([이용약관](https://www.openfiscaldata.go.kr/mo/ko/cn/UOPKOCNA09), [공공데이터 이용정책](https://www.openfiscaldata.go.kr/mo/ko/cn/UOPKOCNA10)): 상업적으로도 쓸 수 있고, "기획예산처 공공데이터"를 썼다고 표시해야 합니다. 저작권이 다른 곳에 있는 데이터는 그곳의 조건을 따릅니다. 페이지에 공공누리 제3유형(출처표시, 변경 금지)이 붙어 있는 데이터는 그 조건도 따릅니다. 인증키는 다른 사람에게 주거나 함께 쓸 수 없습니다.
* 공공데이터포털: 데이터마다 이용허락범위가 다릅니다. [기상청 단기예보](https://www.data.go.kr/data/15084084/openapi.do)는 출처를 표시해야 합니다.
* [일본 EDINET](https://disclosure2dl.edinet-fsa.go.jp/guide/static/disclosure/WZEK0030.html): 상업적으로도 쓸 수 있습니다. 출처(EDINET 사이트의 주소와 PDL1.0)를 표시해야 하고, 고치거나 가공해서 쓰면 그 사실도 적어야 합니다. 짧은 시간에 많이 접속하는 것은 금지합니다.
* [미국 SEC EDGAR](https://www.sec.gov/privacy): 허락 없이 복제하고 나눠 줄 수 있고, 출처를 SEC로 적어 달라고 합니다.
* [대만 증권거래소](https://openapi.twse.com.tw): [정부자료개방 이용허락 1.0](https://data.gov.tw/license)을 따릅니다. 상업적으로도 쓸 수 있고, 출처를 표시해야 합니다. 프로그램은 OpenAPI 주소만 씁니다. 거래소 웹사이트에는 [별도 이용 조건](https://www.twse.com.tw/zh/terms/use.html)이 있어, 거래소의 승낙 없이는 자동으로 내려받을 수 없습니다.
* [세계은행](https://datacatalog.worldbank.org/public-licenses): 기본 이용허락은 CC BY 4.0이고, 출처를 표시해야 합니다.

## API 키

키는 한 번 넣어 두면 다음부터 물어보지 않습니다.

```bash
automaticrest key set ecos
automaticrest key status
automaticrest key remove ecos
```

* `key set`은 키를 받는 곳과 방법을 알려 주고, 터미널에서 키를 물어봅니다. 입력하는 키는 화면에 나오지 않고, 명령의 인자로는 받지 않습니다.
* 위 표의 환경 변수로도 줄 수 있습니다. 둘 다 있으면 환경 변수를 먼저 씁니다.
* 화면에는 끝 4자리만 보여 줍니다. 국가법령정보의 `OC`와 SEC의 연락처는 모두 가립니다. 키 전체를 보여 주는 명령은 없습니다.
* 맥에서는 로그인 키체인에 암호화해 둡니다. 자세한 것은 [맥의 키체인](#맥의-키체인)에 있습니다.
* Windows와 Linux에서는 [설정 폴더](#설정-폴더)의 `config/keys`에 연결마다 파일 하나로 저장합니다. 암호화하지는 않고, Linux에서는 내 계정만 읽을 수 있는 권한으로 만듭니다. 이 폴더는 다른 사람에게 보내거나 인터넷에 올리지 마세요.
* 오류 글이나 받은 데이터에 키가 들어 있으면 그 자리를 `****`로 가립니다. 받은 링크에 키가 들어 있을 때도 같으므로, 그 링크를 열 때는 키를 다시 넣어야 합니다.

### 만료일 알림

키를 받은 날, 만료되는 날, 메모를 키와 함께 적어 둘 수 있습니다. 모르면 비워 둡니다.

```bash
automaticrest key set kosis --issued 2026-12-01 --expires 2028-12-01
automaticrest key note kosis --expires 2030-12-01 --memo "회사 계정"
```

* 만료일이 30일 안으로 다가오면 `collect`와 `key status`가 알립니다. 만료일이 지나도 수집은 막지 않습니다.
* 사이트에서 기간을 늘렸으면 `key note`로 날짜만 고칩니다. 키는 다시 묻지 않습니다. `none`을 주면 날짜를 지웁니다.
* `key status`는 연결마다 요청 주소, 끝 4자리, 보관한 곳, 날짜와 남은 날, 메모를 보여 줍니다.

### 맥의 키체인

맥에서 `key set`으로 넣은 키와 날짜, 메모는 로그인 키체인의 `AutomaticREST` 항목 하나에 모입니다. 설정 폴더에는 키가 남지 않습니다.

예전 버전에서 파일에 넣은 키는 옮길 때까지 그대로 씁니다. 옮기려면 터미널에서 실행합니다.

```bash
automaticrest key move
```

* 키체인에서 같은 키를 다시 읽어 본 뒤에 파일을 지웁니다. 옮기지 못하면 파일이 그대로 남습니다.
* 예전 버전은 키체인을 읽지 못합니다. 같은 키로 돌고 있는 예전 버전의 수집이 있으면, 그쪽을 먼저 새 버전으로 바꾼 뒤에 옮기세요.
* 예전 키 파일이 백업에 남아 있을 수 있으면, 사이트에서 키를 새로 받는 편이 확실합니다.

수집은 맥의 확인 창을 띄우지 않습니다. 그래서 `launchd`의 예약 작업(LaunchAgent)으로 돌려도 창 앞에서 멈추지 않습니다. 파이썬을 바꾸거나 다른 방법으로 다시 설치하면 맥이 키를 읽어도 되는지 다시 물을 수 있고, 이때 수집은 `KeyLockedError`로 끝납니다. 터미널에서 한 번 허락하면 다시 읽습니다.

```bash
automaticrest key allow
```

* 창이 뜨면 "항상 허용"을 누릅니다. "허용"은 그 한 번만 허락합니다.
* 예약 작업과 같은 파이썬으로 설치한 `automaticrest`에서 실행해야 합니다.
* 키체인은 맥마다 따로입니다. 맥을 바꾸면 키를 다시 넣어야 할 수 있습니다.

### SEC에 알리는 연락처

SEC의 API에는 키가 없습니다. 대신 SEC는 자동으로 보내는 요청의 `User-Agent`에 [연락처를 밝히라고](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) 합니다. 키 자리에 내 이메일을 넣으면 요청마다 SEC에 보냅니다. 다른 서비스에는 보내지 않습니다.

```bash
automaticrest key set sec
```

기업 목록과 원본 파일을 받는 `sec_www` 연결도 이 연락처를 함께 씁니다. 한 번만 넣으면 되고, 지우면 둘 다 지워집니다.

## 요청 한도

서비스마다 정해진 시간에 보낼 수 있는 요청의 수가 다릅니다. AutomaticREST는 보낸 요청을 세어 그 안에서만 보냅니다. 아래는 서비스가 알리는 한도이고, 2026년 12월에 확인했습니다.

| 연결 | 한도 | 확인한 곳 |
| -- | -- | -- |
| `data.go.kr` | API마다 하루 10,000건(개발계정) | [실거래가](https://www.data.go.kr/data/15126468/openapi.do), [단기예보](https://www.data.go.kr/data/15084084/openapi.do) |
| `finlife` | 하루 10,000건(개인) | [이용약관](https://finlife.fss.or.kr/finlife/api/finlifeApiKey/list.do?menuNo=700034) 제7조 |
| `fred` | 1분 120건 | [오류 안내](https://fred.stlouisfed.org/docs/api/fred/errors.html) |
| `kosis` | 1분 200건 | [개발 가이드](https://kosis.kr/openapi/file/openApi_manual_v1.0.pdf) 1.4.2 |
| `krx` | 하루 10,000건(한국 시간 0시~24시) | [이용약관](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp) 제8조 |
| `opendart` | 1분 1,000건, 하루 20,000건 | [자주 묻는 질문](https://opendart.fss.or.kr/cop/bbs/selectArticleList.do?bbsId=B0000000000000000002) |
| `openfiscal` | API마다 하루 1,000건 | [월별 국가채무](https://www.openfiscaldata.go.kr/op/ko/sd/UOPKOSDA01) 등 두 API의 명세(일별 요청제한 횟수) |
| `sec`, `sec_www` | 둘을 합쳐 1초 10건(여러 컴퓨터에서 보내도 합쳐서 셈) | [개발자 안내](https://www.sec.gov/about/developer-resources) |
| `ecos`, `edinet`, `edinet_dl`, `law`, `twse`, `worldbank` | 알리는 숫자를 찾지 못함 | |

* 초당 한도의 숫자를 알리는 곳은 SEC뿐이라, 다른 연결에서는 1초에 1건까지만 보냅니다. 이 숫자는 AutomaticREST가 정한 것입니다. SEC의 두 연결은 합쳐서 세고, 1초에 8건까지만 보냅니다(한도를 9건으로 두고 그 90%만 씁니다).
* 한도의 90%까지만 씁니다. 하루에 10,000건이면 9,000건까지입니다. 하루는 지난 24시간으로 세고, KRX는 한국 시간 0시에 새로 셉니다.
* 1분까지는 기다렸다 보냅니다. 더 기다려야 하면 보내지 않고 멈추며, 다시 할 수 있는 시각을 알려 줍니다. 그 뒤에 [남은 조각부터 이어받을](#끊긴-수집-이어받기) 수 있습니다.
* 보낸 횟수는 [설정 폴더](#설정-폴더)의 `config`에 적습니다. 프로그램을 다시 켜거나, 둘을 함께 실행하거나, 키를 바꿔도 이어서 셉니다. 다른 프로그램에서 같은 키로 보낸 요청은 세지 못합니다.
* 서비스가 한도를 넘었다고 답하면 다시 보내지 않고 바로 멈춥니다. 서비스가 다시 보낼 시각을 알려 주면 그때까지 요청을 보내지 않습니다.
* 연결하지 못했거나 응답이 도중에 끊겼거나 서비스가 잠깐 멈췄으면(HTTP 502, 503, 504) 2초, 5초, 15초 뒤에 다시 보냅니다. 다시 보낸 요청도 한도에 셉니다. 서비스의 인증서를 확인하지 못했으면 다시 보내지 않고 [바로 멈춥니다](#연결하지-못할-때).

운영계정처럼 내 키의 한도가 다르면 고칩니다.

```bash
automaticrest limit show
automaticrest limit set data.go.kr --day 100000
automaticrest limit set worldbank --second 5 --minute none
automaticrest limit reset data.go.kr
```

`--second`, `--minute`, `--hour`, `--day`에 서비스가 알려 준 한도를 그대로 넣습니다. 고친 한도도 90%까지만 씁니다. 준 단위만 바뀌고, `none`을 주면 그 단위로는 세지 않습니다. `data.go.kr`과 `openfiscal`에서 고친 한도는 모든 API에 똑같이 쓰고, 세는 것은 API마다 따로입니다.

## 데이터 모으기

모을 수 있는 데이터셋과 조건은 명령으로 봅니다.

```bash
automaticrest dataset list
automaticrest dataset list --connection kosis
automaticrest dataset describe apt_trade
```

`dataset describe`가 알려 주는 조건을 옵션으로 줍니다.

```bash
automaticrest collect apt_trade --lawd-cds 11110 11140 --deal-ymds 202411 202412
automaticrest collect ecos_statistic --stat-code 722Y001 --cycle M --start 202401 --end 202412
automaticrest collect opendart_financial_statement --corp-codes 00126380 --bsns-years 2023 2024
automaticrest collect sec_filing --ciks 320193 --forms 10-K 10-Q --start 2024-01-01
automaticrest collect sec_fact --ciks 320193 --concepts us-gaap/Assets us-gaap/NetIncomeLoss
```

* 수집은 조각으로 나누어 받습니다. 지역과 달, 회사와 사업연도, 날짜 같은 것 하나가 조각 하나이고, 조각마다 한 번에 저장합니다. 도중에 끊기면 그 전에 끝난 조각만 남습니다.
* 조건이 틀리면 요청을 보내지 않고 알려 줍니다.
* SEC의 회사는 CIK 번호로 찾습니다. 번호는 `sec_ticker`로 모은 기업 목록에 있습니다. 공시 본문의 낱말로는 찾을 수 없습니다.

### 국가법령정보 법령 전문

`law_text`는 법령ID 하나의 현재 전문을 제목·조·항·호·목·부칙으로 나눠 한 행씩 받습니다. 법령ID는 `law_law` 목록에서 찾습니다.

```bash
automaticrest connection enable law
automaticrest collect law_text --ids 001234 001235
```

* 별표(표)는 받지 않습니다.
* 출처 칸은 늘 `법제처 국가법령정보센터`입니다.

### 미국 기업 목록

`sec_ticker`는 종목 기호가 있는 회사의 이름, 종목 기호, 거래소, CIK 번호를 한 번에 받습니다. 목록이 다른 호스트(www.sec.gov)에 있어서 `sec`과 따로 켭니다.

```bash
automaticrest connection enable sec_www
automaticrest collect sec_ticker
automaticrest data export sec_ticker sec_ticker.csv
```

* 뉴욕증권거래소와 나스닥뿐 아니라 장외(OTC)에서 거래하는 회사와 외국 회사도 들어 있습니다. 한 회사에 종목 기호가 여럿이면 행도 여럿입니다.
* SEC는 이 목록을 때때로 고치며, [범위와 정확성은 보장하지 않는다고](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) 합니다. 종목 기호가 없는 회사는 [EDGAR의 회사 검색](https://www.sec.gov/search-filings)에서 찾습니다.
* 다시 모으면 바뀐 이름과 종목 기호를 새것으로 바꿉니다. SEC의 목록에서 빠진 회사는 지우지 않고 남겨 둡니다.

### 공시 원본 받기

`opendart_xbrl`과 `sec_xbrl`은 한국과 미국의 정기보고서를 찾아 재무제표의 원본(XBRL) 파일을 폴더에 둡니다. 이미 받은 공시는 다시 받지 않습니다. 파일을 열어 값을 꺼내지는 않습니다.

```bash
automaticrest connection enable opendart
automaticrest collect opendart_xbrl --start 2026-12-01 --folder ~/filings

automaticrest connection enable sec
automaticrest connection enable sec_www
automaticrest collect sec_xbrl --ciks 320193 789019 --start 2026-01-01 --folder ~/filings
```

* 처음에는 `--start`로 접수한 첫날을 정합니다. 한 번 끝까지 모으면 다음부터는 `--start`를 빼고 같은 명령을 실행합니다. 마지막으로 끝낸 수집의 마지막 날보다 7일 앞부터 오늘까지의 공시를 다시 보고, 없는 원본만 받습니다. 회사, 서식, 폴더 가운데 하나라도 바꾸면 처음 모으는 것으로 보고 `--start`를 달라고 합니다.
* 새 공시가 없는 날은 오류가 아닙니다.
* `opendart_xbrl`은 모든 회사의 사업보고서, 반기보고서, 분기보고서를 받습니다. `--corp-codes`로 회사를, `--reports`로 종류를 고릅니다. 마감일에는 하루에 2,000건이 넘게 접수되고 한 해에 10,000건이 넘어서, 모두 받으면 오래 걸리고 [하루 한도](#요청-한도)에 닿을 수 있습니다. 멈추면 [이어받습니다](#끊긴-수집-이어받기). 그때도 이미 받은 원본은 다시 받지 않습니다.
* `sec_xbrl`은 `--ciks`로 준 회사의 10-K, 10-KT, 10-Q, 10-QT, 20-F, 40-F를 받습니다. `--forms`로 서식을 고릅니다. 10-K/A 같은 수정 보고서도 늘 함께 받습니다.
* 정정 공시는 접수번호가 새로 나오므로 새 파일로 들어옵니다. 한번 둔 파일은 고치거나 지우지 않습니다.
* `--folder`를 주지 않으면 [설정 폴더](#설정-폴더)의 `data/filings`에 둡니다.

공시마다 ZIP 하나와 JSON 하나가 생기고, 이름은 접수번호입니다. 폴더 이름은 한국이 고유번호 8자리, 미국이 CIK 10자리입니다.

```text
filings/opendart/00126380/20250311001085.json
filings/opendart/00126380/20250311001085.zip
filings/sec/0000320193/0000320193-24-000123.json
filings/sec/0000320193/0000320193-24-000123.zip
```

* JSON을 먼저 쓰고 ZIP을 마지막에 둡니다. 그래서 ZIP이 보이면 다 받은 것입니다.
* 한국은 OpenDART가 준 ZIP 그대로입니다. 미국은 값이 든 XML과 계정 이름이 든 XML(없으면 XSD)을 ZIP 하나로 묶습니다.

| JSON의 칸 | 뜻 |
| -- | -- |
| `format` | 이 모양의 판. 지금은 1 |
| `source` | `opendart` 또는 `sec` |
| `filing_id` | 접수번호 |
| `company_id`, `company_name` | 회사의 번호(폴더 이름과 같음)와 이름 |
| `report` | 보고서 종류(`사업보고서`, `10-K` 등). 정정 표시는 뺀 것 |
| `amended` | 정정 공시인지. 한국은 보고서 이름 앞에 `[기재정정]`, `[첨부추가]` 같은 표시가 있는 것, 미국은 서식 끝에 `/A`가 있는 것 |
| `period_end` | 보고 기간의 마지막 날. 한국은 보고서 이름에 있는 달의 마지막 날 |
| `filed_at` | 접수한 날 |
| `received_at` | 받은 시각(UTC) |
| `source_urls` | 받은 주소. API 키는 뺀 것 |
| `zip_bytes`, `zip_sha256` | ZIP의 크기와 해시 |

찾은 공시는 저장소의 표에도 한 행씩 들어가고, `data show`와 `data export`로 봅니다. `status`가 `saved`면 원본이 폴더에 있고 `file`이 그 자리입니다. `no_file`은 서비스에 원본이 없는 공시입니다. 늦게 올라올 수 있어 7일 동안은 다시 봅니다. `broken`은 받은 파일이 올바르지 않아 두지 않은 공시이고, 까닭은 `message`에 있습니다. 더 앞의 공시를 다시 보려면 `--start`를 줍니다.

`opendart_xbrl_taxonomy`는 OpenDART가 알려 주는 XBRL 표준 계정의 ID와 한글·영문 이름을 재무제표 구분마다 표로 받습니다.

### 일본 공시

기업 목록은 키 없이 받습니다. 서류 목록과 값은 EDINET의 무료 API 키가 있어야 합니다. 키를 받는 방법은 [EDINET API 설명서](https://disclosure2dl.edinet-fsa.go.jp/guide/static/disclosure/WZEK0110.html) 2장에 있습니다. 기업 목록은 다른 호스트에 있어서 `edinet`과 따로 켭니다.

```bash
automaticrest connection enable edinet_dl
automaticrest collect edinet_code

automaticrest key set edinet
automaticrest connection enable edinet
automaticrest collect edinet_document --start 2024-06-24 --end 2024-06-28 --edinet-codes E02144 --doc-types 120
automaticrest collect edinet_value --doc-ids S100TR7I
```

* `edinet_code`에는 상장하지 않은 회사와 주식을 많이 가진 개인도 들어 있습니다. 상장사는 `listed`가 `上場`입니다. `secCode`는 종목 코드 뒤에 0을 붙인 5자리입니다.
* `edinet_code`를 다시 모으면 바뀐 이름과 코드를 새것으로 바꿉니다. EDINET의 목록에서 빠진 회사는 지우지 않고 남겨 둡니다.
* `edinet_document`는 회사가 아니라 날짜로 받습니다. 하루에 요청 하나이고, 한 번에 366일까지, 10년이 지나지 않은 날만 됩니다. 회사(`--edinet-codes`)와 서류 종류(`--doc-types`)는 받은 목록에서 고르는 것이라 요청 수를 줄이지 않습니다.
* 서류 종류는 120 유가증권보고서(1년에 한 번 내는 사업보고서), 140 분기보고서, 160 반기보고서, 180 임시보고서, 350 대량보유보고서 등입니다.
* 취하됐거나 열람 기간이 끝난 서류는 번호만 남고 다른 칸이 비어 있습니다. 회사나 서류 종류를 고르면 이런 서류는 나오지 않습니다.
* `edinet_value`는 `csvFlag`가 1인 서류의 숫자와 글을 모두 받습니다. 그런 값이 없거나 번호가 틀린 서류는 오류 없이 0행입니다. `--elements jppfs_cor:Assets`처럼 항목을 고를 수 있습니다.
* 값이 `-`이면 0이라는 뜻입니다. 긴 글은 EDINET이 30,000자에서 자릅니다.

### 대만 공시

키가 필요 없고, 꼭 줘야 하는 조건도 없습니다.

```bash
automaticrest connection enable twse
automaticrest collect twse_company
automaticrest collect twse_income_statement
automaticrest collect twse_balance_sheet --industries ci fh
automaticrest collect twse_monthly_revenue
automaticrest collect twse_announcement
```

* **거래소는 가장 최근 것만 줍니다.** 재무제표는 최근 분기, 월 매출은 최근 달, 중대 공시는 최근 하루입니다. 지난 기간은 받을 수 없으므로, 새로 나올 때마다 모아야 쌓입니다. 이미 모은 기간은 지우지 않고 남겨 둡니다.
* 증권거래소에 상장한 회사만 있습니다. 장외시장(TPEx)의 회사는 없습니다.
* `twse_company`를 다시 모으면 바뀐 이름을 새것으로 바꿉니다. 거래소를 떠난 회사가 목록에서 사라져도 저장해 둔 행은 남습니다.
* 칸 이름은 거래소가 쓰는 중국어 그대로입니다. `公司代號`가 종목 코드이고, 재무제표의 칸은 업종마다 다릅니다.
* 연도(`年度`)와 날짜는 민국년입니다. 1911을 더하면 서기입니다. `115`는 2026년, `11511`은 2026년 11월입니다.
* 재무제표와 월 매출의 금액은 1,000 대만 달러 단위이고, 주당 금액만 대만 달러입니다. 손익계산서의 값은 1월부터 그 분기까지의 합입니다.

### 끊긴 수집 이어받기

한도에 닿거나 연결이 끊겨 멈춘 수집은 남은 조각부터 이어받습니다.

```bash
automaticrest run resume
automaticrest run resume run_…
```

* 번호를 주지 않으면 끝나지 않고 멈춘 수집 가운데 마지막에 시작한 것을 이어받습니다. 번호는 `run show`에 나옵니다.
* 지금 다른 곳에서 돌고 있는 수집은 이어받지 않습니다. 번호를 주면 돌고 있다고 알려 줍니다.
* 저장을 마친 조각은 다시 받지 않습니다. 받다가 끊긴 조각은 처음부터 받습니다.
* `collect`로 같은 수집을 다시 실행하면 이어받지 않고 처음부터 새로 받습니다. 같은 행이 두 번 들어가지는 않습니다.

### 매일 모으기

AutomaticREST에는 예약 실행 기능이 없습니다. 운영체제에 있는 도구로 수집 명령을 매일 돌리면 됩니다. 예약할 때는 프로그램의 전체 경로를 적어야 합니다. 터미널에서 `command -v automaticrest`(Windows에서는 `where automaticrest`)로 찾고, 가상 환경에 설치했다면 `.venv/bin/automaticrest`(Windows에서는 `.venv\Scripts\automaticrest.exe`)에 있습니다. 같은 명령을 다시 실행하면 새 행과 값이 바뀐 행만 들어갑니다.

아래는 세계은행 인구를 매일 오전 3시에 모으는 예입니다. `계정`은 자기 계정 이름으로 바꿉니다.

* macOS: 로그인한 계정의 LaunchAgent를 `~/Library/LaunchAgents/com.automaticrest.worldbank.plist`로 만들고, `launchctl load ~/Library/LaunchAgents/com.automaticrest.worldbank.plist`로 켭니다.

  ```xml
  <?xml version="1.0" encoding="UTF-8"?>
  <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
  <plist version="1.0">
  <dict>
    <key>Label</key><string>com.automaticrest.worldbank</string>
    <key>ProgramArguments</key>
    <array>
      <string>/Users/계정/.local/bin/automaticrest</string>
      <string>collect</string>
      <string>worldbank_data</string>
      <string>--indicators</string><string>SP.POP.TOTL</string>
      <string>--countries</string><string>KOR</string>
      <string>--date</string><string>2015:2024</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>0</integer></dict>
  </dict>
  </plist>
  ```

* Windows: 이 명령으로 작업 스케줄러에 매일 도는 작업을 만듭니다.

  ```bat
  schtasks /Create /SC DAILY /ST 03:00 /TN automaticrest /TR "C:\Users\계정\.local\bin\automaticrest.exe collect worldbank_data --indicators SP.POP.TOTL --countries KOR --date 2015:2024"
  ```

* Linux: `crontab -e`를 열어 한 줄을 더합니다.

  ```cron
  0 3 * * * /home/계정/.local/bin/automaticrest collect worldbank_data --indicators SP.POP.TOTL --countries KOR --date 2015:2024
  ```

* [공시 원본](#공시-원본-받기)은 `--start`를 빼고 예약합니다. 예를 들어 `collect opendart_xbrl --folder /Users/계정/filings`를 매일 돌리면 새 공시의 원본만 받습니다. 먼저 같은 명령에 `--start`를 더해 직접 한 번 끝까지 모아 둡니다.
* 연결은 미리 켜 두어야 합니다. 꺼져 있으면 요청을 보내지 않고 종료 코드 3으로 끝납니다.
* 컴퓨터가 꺼져 있으면 그날은 건너뜁니다. `automaticrest run show`로 마지막 수집을 확인하고, 빠졌으면 명령을 직접 실행합니다.

## 모은 데이터

```bash
automaticrest run show
automaticrest data show apt_trade --limit 10
automaticrest data export apt_trade out/apt_trade.csv
```

* 데이터는 [설정 폴더](#설정-폴더)의 `data/data.sqlite3`에 데이터셋마다 표 하나로 들어갑니다. SQLite 파일 하나이고, 따로 설치할 것은 없습니다.
* 다시 받은 값이 달라졌으면 새 값으로 바꾸고, 옛 값은 `replaced_rows` 표에 남깁니다. 수집 둘이 겹치면 나중에 받기 시작한 값이 남습니다.
* 아파트 매매 실거래가처럼 행마다 번호가 없는 데이터는 지역과 달 같은 묶음을 통째로 견줍니다. 다시 받은 묶음에 없는 행은 빼서 `replaced_rows`에 남깁니다. 받은 행이 하나도 없으면 저장해 둔 행을 그대로 둡니다. 서비스가 알린 전체 건수보다 적게 받으면 저장하지 않고 오류로 알립니다. 받지 못한 행까지 빠진 것으로 보면 안 되기 때문입니다.
* 값은 모두 글자로 저장합니다. 숫자로 견주거나 계산할 때는 `CAST(value AS REAL)`처럼 바꿔서 씁니다.
* 언제 어떤 조건으로 모았는지는 `runs` 표(수집)와 `pieces` 표(끝난 조각)에 남고, `run show`로 봅니다. `pieces`의 `collected_at`은 그 조각을 받기 시작한 시각입니다.
* `data export`는 이미 있는 파일을 바꾸지 않습니다. 바꾸려면 `--overwrite`를 줍니다.

## 데이터베이스로 보내기

모은 데이터를 데이터베이스 서버의 API로 이어서 보낼 수 있습니다. 켜지 않으면 아무것도 보내지 않고, 켜도 이 PC의 저장소에는 그대로 저장합니다. 서버는 따로 있어야 하고, PostgreSQL 같은 데이터베이스에 직접 붙지는 않습니다.

```bash
automaticrest db address http://localhost:8710
automaticrest key set db
automaticrest connection enable db
automaticrest db status
```

* 주소를 정하지 않으면 `http://localhost:8710`입니다. 다른 컴퓨터로는 `https`로만 보냅니다. 주소를 바꾸면 연결이 꺼지므로 다시 켭니다.
* `key set db`에는 서버에서 발급한 토큰을 넣습니다. 표의 이름은 데이터셋의 이름과 같습니다. 토큰은 [API 키](#api-키)와 같은 방법으로 보관하고, 환경 변수 `AUTOMATICREST_DB_TOKEN`으로도 줄 수 있습니다.
* 켜 두면 모으는 동안 저장한 조각을 약 10초마다 모아서 보내고, 끝날 때 남은 것을 보냅니다. **켜기 전에 모은 조각도 처음부터 차례로 갑니다.**
* 서버가 꺼져 있거나 답하지 않아도 수집은 이어집니다. 보내지 못한 조각은 남아 있다가 다음에 모을 때 먼저 갑니다. 바로 보내려면 `automaticrest db send`를 실행하고, 저절로 가게 하려면 [보내기를 켜 둡니다](#보내기를-켜-두기).
* 조각마다 번호가 있고, 다시 보내도 번호와 내용이 같습니다. 서버는 같은 조각을 두 번 넣지 않습니다.
* 조각에서 새로 넣거나 바뀐 것만 보냅니다. 그대로인 행만 있는 조각은 보내지 않습니다.
* 처음 보내는 데이터셋이거나 칸이 늘었으면 서버에서 사람이 표의 모양을 확인할 때까지 기다립니다. 확인한 뒤에 `db send`를 실행하거나 다음에 모으면 이어서 갑니다. [보내기를 켜 두었으면](#보내기를-켜-두기) 확인한 뒤에 명령을 치지 않아도 됩니다. 기다리는 까닭은 `db status`에 나옵니다.
* 값은 모두 글자로 보냅니다. 서버에 있는 열의 이름은 영문 소문자와 밑줄로 바꾸고(`corpName`은 `corp_name`), 영문이 아닌 이름은 `c_3fa29b10` 같은 이름으로 바꿉니다. 원래 이름도 함께 보냅니다.
* OpenDART의 네 데이터셋(`opendart_corp_code`, `opendart_company`, `opendart_disclosure`, `opendart_financial_statement`)은 표와 열의 한국어 이름과 뜻을 데이터보다 먼저 알립니다. 서버의 확인 화면에 이름, 타입, 민감도가 채워진 채로 나오므로 사람이 이름을 적지 않아도 됩니다. 열의 이름은 [OpenDART 개발가이드](https://opendart.fss.or.kr/guide/main.do)를 따릅니다. 재무제표의 금액만 숫자로 저장하자고 알리고, 번호와 날짜는 글자로 둡니다. 이름과 뜻을 받지 않는 서버에는 데이터만 보냅니다.
* 토큰의 한도를 1분 60건, 하루 10,000건으로 보고 [그 90%까지만](#요청-한도) 보냅니다. 토큰의 한도가 다르면 `limit set db`로 고칩니다.

행마다 번호가 없는 데이터셋(재무제표, 아파트 매매 실거래가, 법령 등)은 [묶음을 통째로](#모은-데이터) 바꿉니다. 묶음에서 한 행만 달라졌어도 그 묶음의 행을 모두 보내고, 서버도 그 묶음만 새 행으로 바꿉니다. 보내지 않은 묶음은 그대로 둡니다. 서버가 묶음 바꾸기를 아직 받지 않으면 그 데이터셋의 조각만 남고, 나머지 데이터셋은 갑니다.

다른 데이터베이스로 바꿨거나 서버의 데이터를 비웠으면 이미 보낸 조각도 처음부터 다시 보냅니다.

```bash
automaticrest db send --from-start
automaticrest db send opendart_disclosure --from-start
```

서버에서 사람이 되돌린 조각은 다시 보내도 들어가지 않습니다. 다시 모아도 값이 그대로면 보낼 행이 없으므로 들어가지 않습니다.

### 보내기를 켜 두기

```bash
automaticrest db watch
```

멈출 때까지(Ctrl+C) 끝나지 않는 명령입니다. 켜 둔 동안 저장소를 30초마다 보고, 새로 모은 조각과 앞에서 보내지 못한 조각을 저절로 보냅니다. 수집은 따로 실행합니다.

* 서버에서 사람의 확인을 기다리는 데이터셋은 맨 앞의 조각 하나만 보내 다시 물어봅니다. 30초 뒤부터 두 배씩 늘려 5분마다 묻고, 확인되면 나머지를 이어서 보냅니다. 기다리는 데이터셋이 많으면 30초에 하나씩 돌아가며 묻고, 하나가 확인되면 나머지에도 곧 다시 묻습니다.
* 서버가 꺼져 있거나 토큰이 맞지 않으면 1분 뒤부터 두 배씩 늘려 10분마다 다시 해 봅니다.
* 보낼 것이 없으면 서버에 요청을 보내지 않습니다. `db` 연결을 끄면 다시 켤 때까지 기다립니다.
* 보낸 것과 보내지 못한 까닭을 시각과 함께 표준 오류에 씁니다. 까닭이 앞과 같으면 되풀이해 쓰지 않습니다.
* 컴퓨터를 켤 때마다 저절로 켜지게 하려면 macOS의 launchd나 Linux의 systemd에 이 명령을 등록합니다.

## 다른 프로그램에서 쓰기

모든 명령에 `--json`을 줄 수 있습니다. 결과는 JSON 하나로 표준 출력에, 진행 상황은 표준 오류에 씁니다.

```json
{"ok": true, "run_id": "run_…", "dataset": "worldbank_data", "piece_count": 1, "received": 10, "added": 10, "changed": 0, "unchanged": 0, "removed": 0}
{"ok": false, "error": {"name": "ConnectionDisabledError", "message": "…"}}
{"ok": false, "run_id": "run_…", "error": {"name": "RequestLimitReached", "message": "…", "retry_at": "2026-12-25T01:00:00+00:00"}}
```

시작한 수집이 실패하면 이어받을 때 쓸 `run_id`가 들어 있습니다. `retry_at`은 한도 때문에 멈췄고 다시 할 수 있는 시각을 알 때만 있습니다.

| 종료 코드 | 뜻 |
| -- | -- |
| 0 | 성공 |
| 1 | 실패(서비스의 오류, 저장 오류, 사람이 하지 않기로 함) |
| 2 | 명령이나 조건이 틀림 |
| 3 | 연결이 꺼져 있음 |
| 4 | API 키가 없음 |
| 5 | 요청 한도에 닿아 멈춤 |
| 130 | 실행하는 도중에 멈춤 |
| 141 | 출력을 읽는 쪽이 먼저 닫음(`dataset list \| head -1`처럼 앞부분만 읽을 때) |

파이썬에서는 이렇게 씁니다.

```python
from pathlib import Path

from automaticrest.catalog import CATALOG
from automaticrest.load import DataStore
from automaticrest.runner import collect

population = CATALOG["worldbank_data"]
result = collect(population.plan({"indicators": ["SP.POP.TOTL"], "countries": ["KOR"]}))
print(result.loaded)

DataStore().export_csv(population.dataset, Path("out/population.csv"))
```

[공시 원본](#공시-원본-받기)에서 주지 않은 기간은 `automaticrest` 명령만 저절로 채웁니다. 파이썬에서는 `automaticrest.runner`의 `since_last("opendart_xbrl", 조건)`이 돌려준 조건을 `plan()`에 넘깁니다.

끊긴 수집은 `automaticrest.runner`의 `resume(run_id)`으로 이어받습니다. `collect()`의 `on_start`에 함수를 주면 시작할 때 수집 번호를 받고, `on_send`에 함수를 주면 [데이터베이스로 보낸](#데이터베이스로-보내기) 결과를 받습니다. 지금 다른 곳에서 돌고 있는 수집이면 `RunInUseError`(`automaticrest.load`)가 납니다. 한도에 닿으면 `RequestLimitReached`(`automaticrest.limits`)가 나고, `retry_at`에 다시 할 수 있는 시각이 있습니다.

저장소에 넣지 않고 CSV로 바로 받으려면 `automaticrest.collect.presets` 아래의 모듈을 씁니다.

```python
from automaticrest.collect.presets.worldbank import collect_worldbank
from automaticrest.outbound import Outbound

path = collect_worldbank(
    Path("out"),
    "SP.POP.TOTL",
    "KOR",
    date="2015:2024",
    transport=Outbound("worldbank"),
)
```

`transport`에는 그 서비스의 연결 이름으로 만든 `Outbound`를 넘깁니다. 넘기지 않으면 요청을 보내지 않고 오류를 냅니다. 키가 필요한 모듈은 키를 함수의 인자로 받거나 환경 변수에서 읽습니다. `key set`으로 넣은 키는 읽지 않습니다.

### 키를 넣는 화면 만들기

`automaticrest.key_setup`에 화면에서 부를 함수가 있습니다.

```python
from automaticrest.key_setup import add_key, check_key, list_connections, unlock_keys

list_connections()  # 연결마다 키가 있는지, 만료일, 키를 받는 곳과 방법
check_key("ecos", value="…", enable=True)  # 보관하지 않고 확인만
add_key("ecos", "…", expires_on="2028-12-31")
unlock_keys()  # 맥의 창으로 허락받기
```

* 결과는 그대로 JSON으로 바꿀 수 있는 사전입니다. 결과와 오류의 글, 감사 로그에 키를 담지 않고, 끝 4자리도 알려 주지 않습니다. 여러 스레드에서 함께 불러도 됩니다.
* `add_key`는 없던 키만 넣습니다. 이미 있으면 `KeyExistsError`(`automaticrest.keys`)가 납니다. 있는 키를 바꾸고 지우는 것은 터미널에서만 합니다.
* `check_key`는 가벼운 요청을 한 번 보냅니다. 이 요청도 [한도](#요청-한도)에 셉니다. 꺼진 연결이면 `ConnectionDisabledError`(`automaticrest.outbound`)가 나고 보내지 않습니다. 사용자가 켜겠다고 했을 때만 `enable=True`를 주세요. 연결은 켜진 채로 남습니다.
* `list_connections`의 `key`는 `saved`(있음), `missing`(없음), `locked`(맥에서 다시 허락해야 읽을 수 있음), `unreadable`(읽을 수 없음) 가운데 하나이고, 키가 필요 없는 연결이면 `None`입니다. `locked`일 때 `unlock_keys`를 부르면 맥이 창을 띄웁니다.

`check_key`의 `result`는 다섯 가지이고, `message`에 까닭이 한 줄로 있습니다.

| `result` | 뜻 |
| -- | -- |
| `ok` | 이 키로 데이터를 받음. SEC의 연락처는 요청을 받아 주었다는 뜻이고, 맞는 이메일인지는 알 수 없음 |
| `wrong` | 키의 모양이 틀렸거나, 서비스가 이 키를 쓸 수 없다고 답함 |
| `needs_approval` | 활용신청 승인이나 IP 등록이 남았을 때의 답을 받음. 공공데이터포털과 국가법령정보는 키가 틀렸을 때도 똑같이 답함 |
| `unreachable` | 연결하지 못했거나 뜻밖의 답이 와서 확인하지 못함 |
| `limited` | 요청 한도에 닿아 확인하지 못함. 알 수 있으면 `retry_at`에 다시 할 수 있는 시각이 있음 |

## 연결 켜고 끄기

외부 서비스 하나가 연결 하나입니다. 설치 직후에는 모든 연결이 꺼져 있고, 꺼진 연결로는 요청이 나가지 않습니다. API 키를 넣어도 연결은 켜지지 않습니다.

```bash
automaticrest connection list
automaticrest connection enable worldbank
automaticrest connection disable worldbank
```

* 켤 때는 터미널에서 직접 확인을 입력해야 합니다.
* 수집하는 도중에 끄면 다음 요청부터 나가지 않습니다.
* 연결마다 정해진 호스트로만 요청을 보냅니다. 호스트를 바꿀 수 있는 것은 [`db`](#데이터베이스로-보내기)뿐입니다. 연결 이름과 호스트는 `connection list`에 나옵니다.

켜고 끈 상태는 [설정 폴더](#설정-폴더)의 `config`에 저장합니다.

### 연결하지 못할 때

오류 글의 괄호 안에 까닭의 이름이 나옵니다.

| 이름 | 뜻 |
| -- | -- |
| `gaierror` | 서비스의 주소를 찾지 못함. 인터넷이 끊겼을 때 납니다. |
| `TimeoutError` | 정한 시간 안에 답이 오지 않음 |
| `ConnectionRefusedError`, `ConnectionResetError` | 서비스나 중간의 네트워크가 연결을 거절하거나 끊음 |
| `SSLCertVerificationError` | 서비스의 인증서를 확인하지 못함 |

`SSLCertVerificationError`가 나면 아래를 확인하세요. 인증서를 확인하지 않고 보내는 방법은 없습니다.

* python.org에서 받은 파이썬을 쓰는 Mac: 응용 프로그램의 Python 폴더에 있는 [`Install Certificates.command`](https://docs.python.org/3/using/mac.html#installation-steps)를 한 번 실행해야 합니다.
* 컴퓨터의 시각이 맞는지 봅니다.
* 보안 프로그램이나 회사 네트워크가 연결을 검사하면, 거기에서 쓰는 인증서가 이 컴퓨터에 있어야 합니다.

## 감사 로그

밖으로 나간 요청, 연결을 켜고 끈 일, API 키를 넣고 옮기고 지운 일을 감사 로그에 남깁니다.

```bash
automaticrest audit show
automaticrest audit show --limit 100
automaticrest audit verify
```

* 요청마다 보내기 전에 한 번, 끝난 뒤에 한 번 기록합니다. 실패한 요청과 꺼진 연결이라 막은 요청도 남습니다.
* 시각, 연결, 호스트, 결과, HTTP 상태, 크기, 걸린 시간, 실행한 계정을 적습니다. 실패한 요청에는 오류의 종류를 적고, 연결하지 못했으면 그 까닭의 이름도 적습니다.
* 다시 보낸 요청은 따로 기록하고, 몇 번째 시도인지 적습니다. 한도에 닿아 보내지 않은 요청은 기록하지 않습니다.
* 명령이나 `collect()`로 모을 때의 요청에는 데이터셋 이름, 수집 번호, 조각 번호도 적습니다. `runs`와 `pieces` 표의 번호와 같습니다.
* API 키, 요청 주소와 조건, 받은 내용은 적지 않습니다. 요청 내용은 해시로만 남습니다.
* 기록을 남기지 못하면 요청을 보내지 않고 `AuditLogError`를 냅니다. 연결도 켜지지 않고 키도 바뀌지 않습니다. 연결을 끄고 키를 지우는 것은 기록을 남기지 못해도 됩니다.
* 기록은 더하기만 합니다. 고치거나 지우는 기능은 없습니다.
* `audit show`는 마지막 기록 20개를 보여 줍니다. 로그를 본 일도 기록에 남습니다.
* `audit verify`는 기록이 빠지거나 바뀌지 않았는지 검사합니다. 문제가 있거나 확인할 수 없으면 종료 코드가 1입니다.

감사 로그는 [설정 폴더](#설정-폴더)의 `audit`에 저장합니다.

## 설정 폴더

`AUTOMATICREST_HOME` 환경 변수로 폴더를 바꿀 수 있습니다.

| 운영체제 | 폴더 |
| -- | -- |
| Windows | `%LOCALAPPDATA%\automaticrest` |
| macOS | `~/Library/Application Support/automaticrest` |
| Linux | `~/.local/share/automaticrest` |

## 개발 환경

Python 3.10 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

## 라이선스

[Apache License 2.0](LICENSE)
