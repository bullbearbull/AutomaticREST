"""법령 시간표의 경계 사례를 살피는 테스트 — 지어낸 법령만 쓴다."""

from __future__ import annotations

from itertools import pairwise

from automaticrest.law_timeline import LawVersion, build_timeline

FIELDS = (
    "법령ID",
    "법령명",
    "공포일자",
    "공포번호",
    "시행일자",
    "순서",
    "구분",
    "조문번호",
    "조문가지번호",
    "항번호",
    "항가지번호",
    "호번호",
    "호가지번호",
    "목번호",
    "목가지번호",
    "조문제목",
    "조문시행일자",
    "내용",
    "부칙공포일자",
    "부칙공포번호",
)


def _row(kind: str, text: str, **values: str) -> dict[str, str]:
    """빈 칸을 채운 행 하나를 만든다."""
    row = dict.fromkeys(FIELDS, "")
    row.update(values)
    row["구분"] = kind
    row["내용"] = text
    return row


def _article(
    number: int,
    title: str,
    body: str,
    *,
    move_from: str = "",
    move_to: str = "",
) -> list[dict[str, str]]:
    """조 하나와 항 하나를 만든다."""
    label = f"제{number}조"
    head = _row("조", f"{label}({title})", 조문번호=str(number), 조문제목=title)
    if move_from:
        head["조문이동이전"] = move_from
    if move_to:
        head["조문이동이후"] = move_to
    hang = _row(
        "항",
        f"① {body}",
        조문번호=str(number),
        항번호="①",
        조문제목=title,
    )
    return [head, hang]


def _version(
    day: str,
    rows: list[dict[str, str]],
    *,
    number: str = "100",
    promulgated: str = "2020-01-01",
    received: str = "2020-01-02T00:00:00",
    mst: str = "1",
) -> LawVersion:
    """판 하나를 만든다."""
    numbered = []
    for index, row in enumerate(rows, start=1):
        copied = dict(row)
        copied["순서"] = str(index)
        copied["시행일자"] = day.replace("-", "")
        copied["공포번호"] = number
        numbered.append(copied)
    return LawVersion(
        mst=mst,
        effective_on=day,
        promulgated_on=promulgated,
        number=number,
        received_at=received,
        rows=numbered,
    )


def _years(rows_by_year: list[list[dict[str, str]]]) -> list[LawVersion]:
    """해마다의 행으로 판들을 만든다."""
    return [
        _version(
            f"{2020 + step}-02-01",
            rows,
            number=str(100 + step),
            promulgated=f"{2020 + step}-01-01",
            mst=str(step + 1),
        )
        for step, rows in enumerate(rows_by_year)
    ]


def test_a_first_item_stuck_to_the_period_is_still_split() -> None:
    """마침표에 붙은 첫 호도 번호로 나눈다."""
    base = {"조문번호": "4", "조문제목": "가상"}
    intro = "① 다음 각 호의 것을 말한다."
    split = [
        _row("조", "제4조(가상)", **base),
        _row("항", intro, 항번호="①", **base),
        _row("호", "1. 연필", 항번호="①", 호번호="1.", **base),
        _row("호", "2. 공책", 항번호="①", 호번호="2.", **base),
    ]
    block = [_row("조", f"제4조(가상) {intro}1. 연필2. 공책", **base)]
    timeline = build_timeline(_years([split, block, split]))

    assert len(timeline.spans) == len(split)
    assert {span.valid_from for span in timeline.spans} == {"2020-02-01"}


def test_a_moved_article_closes_the_gone_span_at_its_new_place() -> None:
    """빈 자리로 옮겨 온 조는 그 자리의 삭제 구간을 먼저 닫는다."""
    first = _version(
        "2020-02-01",
        _article(1, "목적", "첫 글이다.") + _article(2, "정의", "둘째 글이다."),
    )
    without_first = _version(
        "2021-02-01",
        _article(2, "정의", "둘째 글이다."),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    moved = _version(
        "2022-02-01",
        _article(1, "정의", "둘째 글이다.", move_from="000200", move_to="000100"),
        number="102",
        promulgated="2022-01-01",
        received="2022-01-02T00:00:00",
        mst="3",
    )
    timeline = build_timeline([first, without_first, moved])

    for place in ("제1조", "제1조제1항"):
        spans = sorted(
            (span for span in timeline.spans if span.place == place),
            key=lambda span: span.valid_from,
        )
        assert [span.change for span in spans] == ["new", "deleted", "moved"]
        assert all(a.valid_to < b.valid_from for a, b in pairwise(spans))
