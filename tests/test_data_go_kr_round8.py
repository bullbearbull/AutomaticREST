"""공공데이터포털 JSON 응답의 UTF-8 BOM 처리를 검증한다."""

from __future__ import annotations

import json
from collections.abc import Sequence

from automaticrest.collect import client as collect
from automaticrest.collect.presets.data_go_kr import DataGoKrClient


class FakeTransport:
    """준비한 응답만 돌려주는 가짜 전송."""

    def __init__(self, responses: Sequence[tuple[int, bytes]]) -> None:
        self._responses = list(responses)

    def __call__(self, url: str, timeout: float) -> tuple[int, bytes]:
        del url, timeout
        return self._responses.pop(0)


def test_json_response_with_utf8_bom_is_parsed() -> None:
    """앞에 UTF-8 BOM이 붙은 JSON 응답도 XML과 똑같이 해석해야 한다."""
    payload = {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": {
                "items": {"item": [{"name": "가나다"}]},
                "totalCount": 1,
                "pageNo": 1,
            },
        }
    }
    body = ("\ufeff" + json.dumps(payload, ensure_ascii=False)).encode("utf-8")
    client = DataGoKrClient(
        "fake-data-key",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )

    rows = client.get_items("/1234567/SampleService/getSample", {})

    assert rows == [{"name": "가나다"}]
