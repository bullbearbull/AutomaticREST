# AutomaticREST

외부 API에서 데이터를 가져와 저장하는 파이썬 패키지입니다. 지금은 개발 초기이고, 아직 배포한 버전이 없습니다.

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
