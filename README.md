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

결과는 CSV 파일로 저장합니다. 요청은 [켠 연결](#연결-켜고-끄기)로만 나갑니다. 키가 필요 없는 세계은행을 예로 들면, 연결을 켠 뒤 이렇게 씁니다.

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

켜고 끈 상태는 아래 폴더의 `config`에 저장합니다. `AUTOMATICREST_HOME` 환경 변수로 폴더를 바꿀 수 있습니다.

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
