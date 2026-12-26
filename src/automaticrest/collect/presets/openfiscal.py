"""열린재정 프리셋 — 요청 주소와 인증키의 자리.

나라의 예산, 결산, 국가채무 같은 재정 데이터를 API 하나에 하나씩 준다. 요청은 모두
`<BASE_URL>/<API 이름>?Key=<인증키>&Type=<xml|json>&pIndex=<쪽>&pSize=<건수>` 모양이고, API마다
조건이 더 붙는다. 데이터를 모으는 코드는 아직 없다.
"""

from __future__ import annotations

SERVICE = "openfiscal"
BASE_URL = "https://openapi.openfiscaldata.go.kr"
KEY_ENV_VAR = "AUTOMATICREST_OPENFISCAL_API_KEY"
KEY_PARAM = "Key"
