"""XML 항목의 같은 이름 태그를 순서대로 남기는 회귀 테스트."""

from __future__ import annotations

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


def test_xml_repeated_child_tags_are_kept_in_order() -> None:
    body = (
        "<response><header><resultCode>00</resultCode></header><body><items>"
        "<item><name>가나다</name><code>A</code><code>B</code><code>A</code></item>"
        "</items><totalCount>1</totalCount><pageNo>1</pageNo></body></response>"
    ).encode()
    client = DataGoKrClient(
        "fake-data-key",
        transport=FakeTransport([(200, body)]),
        limiter=collect.RateLimiter(0.0),
    )

    rows = client.get_items("/1234567/SampleService/getSample", {})

    assert rows == [{"name": "가나다", "code": ["A", "B", "A"]}]
