# AutomaticREST

외부 API에서 데이터를 가져와 저장하는 파이썬 패키지입니다. 지금은 개발 초기이고, 아직 배포한 버전이 없습니다.

## 지원하는 API

모듈은 모두 `automaticrest.collect.presets` 아래에 있습니다. API 키는 함수에 직접 주거나 환경 변수로 줍니다.

| 서비스 | 모으는 것 | 모듈 | 키 환경 변수 |
| -- | -- | -- | -- |
| [공공데이터포털](https://www.data.go.kr) | 아파트 매매 실거래가 | `apt_trade` | `AUTOMATICREST_DATA_GO_KR_API_KEY` |
| [공공데이터포털](https://www.data.go.kr) | 기상청 단기예보 | `kma_forecast` | `AUTOMATICREST_DATA_GO_KR_API_KEY` |
| [한국은행 ECOS](https://ecos.bok.or.kr) | 경제통계 | `ecos` | `AUTOMATICREST_ECOS_API_KEY` |
| [금융감독원 금융상품 비교공시](https://finlife.fss.or.kr) | 금융상품 | `finlife` | `AUTOMATICREST_FINLIFE_AUTH_KEY` |
| [FRED](https://fred.stlouisfed.org) | 미국 경제 지표 | `fred` | `AUTOMATICREST_FRED_API_KEY` |
| [KOSIS](https://kosis.kr) | 국가통계 | `kosis` | `AUTOMATICREST_KOSIS_API_KEY` |
| [KRX](https://openapi.krx.co.kr) | 한국거래소 시세와 지수 등 31종 | `krx` | `AUTOMATICREST_KRX_AUTH_KEY` |
| [국가법령정보](https://open.law.go.kr) | 법령, 판례, 행정규칙, 자치법규, 법령해석례 목록 | `law_go_kr` | `AUTOMATICREST_LAW_OC` |
| [OpenDART](https://opendart.fss.or.kr) | 기업 개황, 공시 목록, 재무제표 | `opendart` | `AUTOMATICREST_OPENDART_API_KEY` |
| [세계은행](https://data.worldbank.org) | 나라별 지표 | `worldbank` | 필요 없음 |

결과는 CSV 파일로 저장합니다. 세계은행의 지표 값은 [데이터베이스에 쌓을](#데이터베이스에-쌓기) 수도 있습니다. 요청은 [켠 연결](#연결-켜고-끄기)로만 나갑니다. 키가 필요 없는 세계은행을 예로 들면, 연결을 켠 뒤 이렇게 씁니다.

```python
from pathlib import Path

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

`transport`에는 그 서비스의 연결 이름으로 만든 `Outbound`를 넘깁니다. 넘기지 않으면 요청을 보내지 않고 오류를 냅니다.

오류 글이나 받은 데이터에 API 키가 들어 있으면 그 자리를 `****`로 가립니다. 받은 링크에 키가 들어 있을 때도 같으므로, 그 링크를 열 때는 키를 다시 넣어야 합니다.

## 데이터베이스에 쌓기

세계은행의 나라별 지표 값은 이 PC의 SQLite 파일 하나에 쌓을 수 있습니다. 따로 설치할 것은 없습니다.

```python
from pathlib import Path

from automaticrest.datasets import WORLDBANK_DATA, worldbank_data
from automaticrest.load import DataStore
from automaticrest.runner import collect

result = collect(worldbank_data(["SP.POP.TOTL", "NY.GDP.MKTP.CD"], "KOR", date="2015:2024"))
print(result.loaded)

DataStore().export_csv(WORLDBANK_DATA, Path("out/worldbank_data.csv"))
```

* 데이터는 [설정 폴더](#설정-폴더)의 `data/data.sqlite3`에 `worldbank_data` 표로 들어갑니다. `export_csv`는 이 표를 CSV로 내보냅니다.
* 같은 수집을 다시 실행해도 같은 행이 두 번 들어가지 않습니다. 출처, 지표, 나라, 시점이 같으면 같은 행입니다.
* 다시 받은 값이 달라졌으면 새 값으로 바꾸고, 옛 값은 `replaced_rows` 표에 남깁니다.
* 지표 하나의 행을 한 번에 저장합니다. 도중에 끊기면 그 전에 끝난 지표만 남습니다.
* 값은 모두 글자로 저장합니다. 숫자로 견주거나 계산할 때는 `CAST(value AS REAL)`처럼 바꿔서 씁니다.
* 언제 어떤 조건으로 모았는지는 `runs` 표(수집)와 `pieces` 표(끝난 지표)에 남습니다.

## 연결 켜고 끄기

외부 서비스 하나가 연결 하나입니다. 설치 직후에는 모든 연결이 꺼져 있고, 꺼진 연결로는 요청이 나가지 않습니다. API 키를 넣어도 연결은 켜지지 않습니다.

```bash
automaticrest connection list
automaticrest connection enable worldbank
automaticrest connection disable worldbank
```

* 켤 때는 터미널에서 직접 확인을 입력해야 합니다.
* 수집하는 도중에 끄면 다음 요청부터 나가지 않습니다.
* 연결마다 정해진 호스트로만 요청을 보냅니다. 연결 이름과 호스트는 `connection list`에 나옵니다.

켜고 끈 상태는 [설정 폴더](#설정-폴더)의 `config`에 저장합니다.

## 감사 로그

밖으로 나간 요청과 연결을 켜고 끈 일을 감사 로그에 남깁니다.

```bash
automaticrest audit show
automaticrest audit show --limit 100
automaticrest audit verify
```

* 요청마다 보내기 전에 한 번, 끝난 뒤에 한 번 기록합니다. 실패한 요청과 꺼진 연결이라 막은 요청도 남습니다.
* 시각, 연결, 호스트, 결과, HTTP 상태, 크기, 걸린 시간, 실행한 계정을 적습니다. 실패한 요청에는 오류의 종류를 적습니다.
* 데이터베이스에 쌓는 수집의 요청에는 데이터셋 이름, 수집 번호, 조각 번호도 적습니다. `runs`와 `pieces` 표의 번호와 같습니다.
* API 키, 요청 주소와 조건, 받은 내용은 적지 않습니다. 요청 내용은 해시로만 남습니다.
* 기록을 남기지 못하면 요청을 보내지 않고 `AuditLogError`를 냅니다. 연결도 켜지지 않습니다. 끄는 것은 기록을 남기지 못해도 됩니다.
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
