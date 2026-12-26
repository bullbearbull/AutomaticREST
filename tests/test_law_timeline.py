"""법령 시간표의 테스트 — 지어낸 법령만 쓰고 네트워크는 쓰지 않는다."""

from __future__ import annotations

import random
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from itertools import pairwise

import pytest

from automaticrest.law_timeline import LawVersion, Timeline, build_timeline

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
    branch: int = 0,
    move_from: str = "",
    move_to: str = "",
    article_day: str = "",
) -> list[dict[str, str]]:
    """조 하나와 항 하나를 만든다."""
    label = f"제{number}조" + (f"의{branch}" if branch else "")
    head = _row(
        "조",
        f"{label}({title})",
        조문번호=str(number),
        조문가지번호=str(branch) if branch else "",
        조문제목=title,
        조문시행일자=article_day,
    )
    if move_from:
        head["조문이동이전"] = move_from
    if move_to:
        head["조문이동이후"] = move_to
    hang = _row(
        "항",
        f"① {body}",
        조문번호=str(number),
        조문가지번호=str(branch) if branch else "",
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


def _places(rows: tuple[dict[str, str], ...]) -> list[tuple[str, str]]:
    """행들의 구분과 내용을 뽑는다."""
    return [(row["구분"], row["내용"]) for row in rows]


def test_amended_and_variant_marks() -> None:
    """표시만 바뀐 글은 구간이 이어지고 옛 표기가 남는다."""
    first = _version("2020-02-01", _article(1, "목적", "가나다를 정한다."))
    second = _version(
        "2021-02-01",
        _article(1, "목적", "가나다를  정한다. <개정 2021. 1. 1.>"),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    third = _version(
        "2022-02-01",
        _article(1, "목적", "라마바를 정한다."),
        number="102",
        promulgated="2022-01-01",
        received="2022-01-02T00:00:00",
        mst="3",
    )
    timeline = build_timeline([third, first, second])
    hang = [span for span in timeline.spans if span.kind == "항"]
    assert len(hang) == 2
    assert hang[0].valid_from == "2020-02-01"
    assert hang[0].valid_to == "2022-01-31"
    assert hang[0].text == "① 가나다를  정한다. <개정 2021. 1. 1.>"
    assert [variant.text for variant in hang[0].variants] == ["① 가나다를 정한다."]
    assert hang[0].variants[0].valid_to == "2021-01-31"
    assert hang[1].change == "amended"
    assert hang[1].previous is hang[0]
    assert hang[1].made_by == "102"
    assert hang[1].valid_to == "2999-12-31"
    assert _places(timeline.as_of("2021-02-01")) == _places(tuple(dict(row) for row in second.rows))


def test_explicit_and_identical_moves() -> None:
    """이동 표시가 있으면 확실하고, 같은 글만으로는 확실하지 않다."""
    first = _version(
        "2020-02-01",
        _article(4, "정의", "같은 글이다.", branch=2) + _article(7, "절차", "옮길 글이다."),
    )
    second = _version(
        "2021-02-01",
        _article(5, "정의", "같은 글이다.", move_from="000402", move_to="000500")
        + _article(9, "절차", "옮길 글이다."),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    timeline = build_timeline([first, second])
    moved = [span for span in timeline.spans if span.change == "moved"]
    assert {(span.place, span.certain) for span in moved} == {
        ("제5조", True),
        ("제5조제1항", True),
        ("제9조", False),
        ("제9조제1항", False),
    }
    keys = {span.place: span.key for span in timeline.spans if span.kind == "조"}
    assert keys["제4조의2"] == keys["제5조"]
    assert keys["제7조"] == keys["제9조"]


def test_similar_text_is_not_a_move() -> None:
    """비슷한 글만으로는 옮긴 것으로 보지 않는다."""
    first = _version("2020-02-01", _article(3, "정의", "가나다를 말한다."))
    second = _version(
        "2021-02-01",
        _article(8, "정의", "가나다를 뜻한다."),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    timeline = build_timeline([first, second])
    assert not [span for span in timeline.spans if span.change == "moved"]
    assert [span.change for span in timeline.spans if span.place == "제3조"] == [
        "new",
        "deleted",
    ]


def test_deleted_and_gone() -> None:
    """삭제라고 적힌 조와 사라진 조를 가른다."""
    first = _version(
        "2020-02-01",
        _article(1, "목적", "첫 글이다.") + _article(2, "정의", "둘째 글이다."),
    )
    deleted = _row("조", "제1조 삭제", 조문번호="1", 조문제목="목적")
    second = _version(
        "2021-02-01",
        [deleted],
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    timeline = build_timeline([first, second])
    gone = [
        span
        for span in timeline.spans
        if span.change == "deleted" and span.place.startswith("제2조")
    ]
    assert gone and all(not span.certain for span in gone)
    marked = [span for span in timeline.spans if span.change == "deleted" and span.place == "제1조"]
    assert len(marked) == 1 and marked[0].certain
    assert marked[0].text == "제1조 삭제"


def test_subunit_move_and_amend_by_number() -> None:
    """항은 같은 글이 새 번호로 가면 옮기고, 나머지는 번호로 잇는다."""

    def rows(first_body: str, second_body: str) -> list[dict[str, str]]:
        head = _row("조", "제1조(목적)", 조문번호="1", 조문제목="목적")
        one = _row("항", f"① {first_body}", 조문번호="1", 항번호="①", 조문제목="목적")
        two = _row("항", f"② {second_body}", 조문번호="1", 항번호="②", 조문제목="목적")
        return [head, one, two]

    first = _version("2020-02-01", rows("가 글이다.", "나 글이다."))
    second = _version(
        "2021-02-01",
        rows("바뀐 글이다.", "가 글이다."),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    timeline = build_timeline([first, second])
    changes = [
        (span.place, span.change)
        for span in timeline.spans
        if span.kind == "항" and span.valid_from == "2021-02-01"
    ]
    assert ("제1조제2항", "moved") in changes
    # 옮긴 글의 옛 번호에 온 새 글은 새 항이고, 사라진 글은 삭제이다.
    assert ("제1조제1항", "new") in changes
    assert ("제1조제2항", "deleted") in changes
    amended = build_timeline(
        [
            first,
            _version(
                "2021-02-01",
                rows("가 글이다.", "바뀐 글이다."),
                number="101",
                promulgated="2021-01-01",
                received="2021-01-02T00:00:00",
                mst="2",
            ),
        ]
    )
    assert [
        span.change
        for span in amended.spans
        if span.place == "제1조제2항" and span.valid_from == "2021-02-01"
    ] == ["amended"]


def test_same_day_winner_and_loser_uncertainty() -> None:
    """같은 날에는 늦게 공포된 법령이 이기고 진 변경은 표시한다."""
    first = _version("2020-02-01", _article(1, "목적", "옛 글이다."))
    loser = _version(
        "2021-02-01",
        _article(1, "목적", "진 글이다.") + _article(2, "정의", "진 조이다."),
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    winner = _version(
        "2021-02-01",
        _article(1, "목적", "옛 글이다."),
        number="102",
        promulgated="2021-01-15",
        received="2021-01-16T00:00:00",
        mst="3",
    )
    timeline = build_timeline([first, loser, winner])
    assert _places(timeline.as_of("2021-02-01")) == _places(tuple(dict(row) for row in winner.rows))
    uncertain = [span for span in timeline.spans if not span.certain]
    assert {span.place for span in uncertain} >= {"제1조제1항", "제2조"}


def test_correction_known_at() -> None:
    """정정된 판은 받은 때에 따라 다르게 답한다."""
    old = _version(
        "2020-02-01",
        _article(1, "목적", "처음 글이다."),
        received="2020-01-02T00:00:00",
    )
    fixed = _version(
        "2020-02-01",
        _article(1, "목적", "고친 글이다."),
        received="2020-03-01T00:00:00",
    )
    timeline = build_timeline([old, fixed])
    assert "고친 글이다." in timeline.as_of("2020-02-01")[1]["내용"]
    assert "처음 글이다." in timeline.as_of("2020-02-01", known_at="2020-02-15T00:00:00")[1]["내용"]


def test_future_wording() -> None:
    """시행일 표시가 있는 글은 그날부터 따로 시작한다."""
    current = _article(6, "절차", "지금 글이다.")
    future = _article(6, "절차", "나중 글이다.", article_day="20270101")
    future[0]["내용"] = "[시행일: 2027. 1. 1.] 제6조(절차)"
    version = _version("2026-02-01", current + future)
    timeline = build_timeline([version])
    assert "지금 글이다." in timeline.as_of("2026-06-01")[1]["내용"]
    later = timeline.as_of("2027-01-01")
    assert "나중 글이다." in later[1]["내용"]
    assert "[시행일: 2027. 1. 1.]" in later[0]["내용"]
    starts = {span.valid_from for span in timeline.spans}
    assert "2027-01-01" in starts


def test_addenda_kept_apart_and_never_end() -> None:
    """부칙은 따로 두고 끝나지 않는다."""
    addendum = _row(
        "부칙",
        "이 법은 공포한 날부터 시행한다.",
        부칙공포일자="20200101",
        부칙공포번호="100",
    )
    first = _version("2020-02-01", [*_article(1, "목적", "글이다."), addendum])
    second = _version(
        "2021-02-01",
        [*_article(1, "목적", "바뀐 글이다."), addendum],
        number="101",
        promulgated="2021-01-01",
        received="2021-01-02T00:00:00",
        mst="2",
    )
    timeline = build_timeline([first, second])
    assert len(timeline.addenda) == 1
    assert timeline.addenda[0].valid_to == "2999-12-31"
    assert timeline.addenda[0].made_by == "100"
    assert not [span for span in timeline.spans if span.kind == "부칙"]


def test_place_with_branch_numbers() -> None:
    """가지번호가 있는 자리를 바르게 적는다."""
    rows = _article(4, "정의", "글이다.", branch=2)
    rows.append(
        _row(
            "호",
            "1의6. 보기이다.",
            조문번호="4",
            조문가지번호="2",
            항번호="①",
            호번호="1의6.",
            조문제목="정의",
        )
    )
    rows.append(
        _row(
            "목",
            "가. 첫째이다.",
            조문번호="4",
            조문가지번호="2",
            항번호="①",
            호번호="1의6.",
            목번호="가.",
            조문제목="정의",
        )
    )
    timeline = build_timeline([_version("2020-02-01", rows)])
    assert [span.place for span in timeline.spans] == [
        "제4조의2",
        "제4조의2제1항",
        "제4조의2제1항제1호의6",
        "제4조의2제1항제1호의6가목",
    ]


def _random_versions(seed: int) -> list[LawVersion]:
    """고정 씨앗으로 법령과 개정을 지어낸다."""
    rng = random.Random(seed)
    articles: dict[int, str] = {number: f"글 {number}이다." for number in range(1, 9)}
    versions: list[LawVersion] = []
    for step in range(14):
        rows: list[dict[str, str]] = [_row("제목", "제1장 총칙", 조문번호="1")]
        for number in sorted(articles):
            rows.extend(_article(number, f"제목{number}", articles[number]))
        rows.append(
            _row(
                "부칙",
                "이 법은 공포한 날부터 시행한다.",
                부칙공포일자="20200101",
                부칙공포번호="100",
            )
        )
        versions.append(
            _version(
                f"{2020 + step}-02-01",
                rows,
                number=str(100 + step),
                promulgated=f"{2020 + step}-01-01",
                received=f"{2020 + step}-01-02T00:00:00",
                mst=str(step + 1),
            )
        )
        action = rng.randrange(5)
        if action == 0 and articles:
            number = rng.choice(sorted(articles))
            articles[number] = f"바뀐 글 {step}이다."
        elif action == 1:
            number = max(articles, default=0) + rng.randrange(1, 4)
            articles[number] = f"새 글 {step}이다."
        elif action == 2 and len(articles) > 3:
            del articles[rng.choice(sorted(articles))]
        elif action == 3 and articles:
            number = rng.choice(sorted(articles))
            moved = max(articles) + rng.randrange(1, 4)
            articles[moved] = articles.pop(number)
        elif articles:
            number = rng.choice(sorted(articles))
            articles[number] = articles[number].replace("이다.", "이다.  <개정 2020. 1. 1.>")
    return versions


def test_random_law_round_trip() -> None:
    """무작위 개정에서도 시행일 행을 글자까지 되돌려준다."""
    for seed in (7, 42, 2026):
        versions = _random_versions(seed)
        timeline = build_timeline(versions)
        for version in versions:
            got = timeline.as_of(version.effective_on)
            assert got == tuple(dict(row) for row in version.rows)


def test_many_rows_are_fast_enough() -> None:
    """많은 행도 몇 초 안에 처리한다."""
    versions = []
    for step in range(30):
        rows: list[dict[str, str]] = []
        for number in range(1, 501):
            body = f"글 {number}이다." if step % 7 else f"바뀐 글 {number} {step}이다."
            rows.extend(_article(number, f"제목{number}", body))
        versions.append(
            _version(
                f"{2020 + step}-02-01",
                rows,
                number=str(100 + step),
                promulgated=f"{2020 + step}-01-01",
                received=f"{2020 + step}-01-02T00:00:00",
                mst=str(step + 1),
            )
        )
    started = time.perf_counter()
    timeline = build_timeline(versions)
    elapsed = time.perf_counter() - started
    assert timeline.spans
    assert elapsed < 10


def test_rows_are_copies() -> None:
    """돌려준 행을 고쳐도 시간표가 바뀌지 않는다."""
    version = _version("2020-02-01", _article(1, "목적", "글이다."))
    timeline = build_timeline([version])
    rows = timeline.as_of("2020-02-01")
    rows[0]["내용"] = "고쳤다."
    assert timeline.as_of("2020-02-01")[0]["내용"] != "고쳤다."
    assert isinstance(version.rows[0], Mapping)


def test_a_rewrite_after_an_announcement_leaves_the_announced_wording_uncertain() -> None:
    announced = _article(1, "목적", "예고 글", article_day="2022-01-01")
    first = _version("2020-01-01", _article(1, "목적", "첫 글") + announced)
    second = _version("2021-01-01", _article(1, "목적", "고친 글"), number="101", mst="2")

    timeline = build_timeline([first, second])

    later = [span for span in timeline.spans if span.valid_from == "2022-01-01"]
    assert later
    assert not any(span.certain for span in later)


def test_an_announcement_the_later_version_leaves_alone_stays_certain() -> None:
    announced = _article(1, "목적", "예고 글", article_day="2022-01-01")
    first = _version("2020-01-01", _article(1, "목적", "첫 글") + announced)
    second = _version("2021-01-01", _article(1, "목적", "첫 글"), number="101", mst="2")

    timeline = build_timeline([first, second])

    later = [span for span in timeline.spans if span.valid_from == "2022-01-01"]
    assert later
    assert all(span.certain for span in later)


def test_a_removal_by_the_losing_act_of_a_day_is_flagged() -> None:
    both = _article(1, "목적", "첫 글") + _article(2, "정의", "뜻")
    first = _version("2020-01-01", both)
    loser = _version("2021-01-01", _article(1, "목적", "첫 글"), number="101", mst="2")
    winner = _version("2021-01-01", both, number="102", mst="3")

    timeline = build_timeline([first, loser, winner])

    kept = [span for span in timeline.spans if span.valid_from == "2021-01-01"]
    assert {span.place for span in kept} >= {"제2조", "제2조제1항"}
    assert not any(span.certain for span in kept if span.place.startswith("제2조"))


def test_known_at_counts_a_version_received_at_that_very_moment() -> None:
    version = replace(
        _version("2020-01-01", _article(1, "목적", "첫 글")),
        received_at="2026-12-26T00:00:00Z",
    )
    timeline = build_timeline([version])
    moment = datetime(2026, 12, 26, tzinfo=timezone.utc)

    assert timeline.as_of("2020-06-01", known_at=moment)
    assert not timeline.as_of("2020-06-01", known_at="2026-12-25T23:59:59Z")


def _split_article(second: str = "둘째 항이다.") -> list[dict[str, str]]:
    """항·호·목을 행으로 나눈 조 하나를 만든다."""
    base = {"조문번호": "1", "조문제목": "목적"}
    first = "① 다음 각 호의 것을 말한다. <개정 2020. 1. 1.>"
    return [
        _row("조", "제1조(목적)", **base),
        _row("항", first, 항번호="①", **base),
        _row("호", "1. 다음 각 목의 것", 항번호="①", 호번호="1.", **base),
        _row("목", "가. 종이로 한다.", 항번호="①", 호번호="1.", 목번호="가.", **base),
        _row("목", "나. 적는다. 다만 빼고 한다.", 항번호="①", 호번호="1.", 목번호="나.", **base),
        _row("목", "다. 그 밖의 것", 항번호="①", 호번호="1.", 목번호="다.", **base),
        _row("호", "2. 2020.1.1 뒤에 정한 것", 항번호="①", 호번호="2.", **base),
        _row("항", f"② {second}", 항번호="②", **base),
    ]


def _block_article(second: str = "둘째 항이다.") -> list[dict[str, str]]:
    """같은 조를 조 행 하나에 모두 적은 모양으로 만든다."""
    rows = _split_article(second)
    text = rows[0]["내용"].replace("(", " (") + " " + "".join(row["내용"] for row in rows[1:])
    return [_row("조", text, 조문번호="1", 조문제목="목적")]


def _rebuilt(timeline: Timeline, day: str) -> Counter[tuple[str, str]]:
    """구간만으로 그날의 행(구분, 내용)을 다시 만든다."""
    found: Counter[tuple[str, str]] = Counter()
    for span in (*timeline.spans, *timeline.addenda):
        if not span.valid_from <= day <= span.valid_to:
            continue
        if span.change == "deleted" and not span.certain:
            continue
        if any(first <= day <= last for first, last in span.folded):
            continue
        older = (v.text for v in span.variants if v.valid_from <= day <= v.valid_to)
        found[(span.kind, next(older, span.text))] += 1
    return found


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


@pytest.mark.parametrize(
    "shapes",
    [
        (_split_article, _block_article, _split_article),
        (_block_article, _split_article, _block_article),
    ],
)
def test_the_same_text_in_one_block_is_not_a_change(
    shapes: tuple[Callable[[], list[dict[str, str]]], ...],
) -> None:
    versions = _years([shape() for shape in shapes])
    timeline = build_timeline(versions)

    assert {span.valid_from for span in timeline.spans} == {"2020-02-01"}
    assert len(timeline.spans) == len(_split_article())
    for version in versions:
        assert timeline.as_of(version.effective_on) == tuple(dict(row) for row in version.rows)
        assert _rebuilt(timeline, version.effective_on) == Counter(
            (row["구분"], row["내용"]) for row in version.rows
        )


def test_a_first_item_stuck_to_the_period_is_still_split() -> None:
    base = {"조문번호": "4", "조문제목": "가상"}
    intro = "① 다음 각 호의 것을 말한다."
    split = [
        _row("조", "제4조(가상)", **base),
        _row("항", intro, 항번호="①", **base),
        _row("호", "1. 연필", 항번호="①", 호번호="1.", **base),
        _row("호", "2. 공책", 항번호="①", 호번호="2.", **base),
    ]
    block = [_row("조", f"제4조(가상) {intro}1. 연필2. 공책", **base)]
    versions = _years([split, block, split])

    timeline = build_timeline(versions)

    assert len(timeline.spans) == len(split)
    assert {span.valid_from for span in timeline.spans} == {"2020-02-01"}
    assert _rebuilt(timeline, "2021-02-01") == Counter((row["구분"], row["내용"]) for row in block)


def test_look_alike_dots_and_hanja_are_not_a_change() -> None:
    """같은 가운뎃점과 한자가 판마다 다른 글자로 와도 바뀐 것이 아니다."""
    versions = _years(
        [
            _article(1, f"기록{dot}유지", f"적고{dot}둔다. 이를 기록({hanja})이라 한다.")
            for dot, hanja in (("\u00b7", "\u91d1"), ("\u318d", "\uf90a"), ("\u00b7", "\u91d1"))
        ]
    )
    timeline = build_timeline(versions)

    assert [span.valid_from for span in timeline.spans] == ["2020-02-01", "2020-02-01"]
    for version in versions:
        assert timeline.as_of(version.effective_on) == tuple(dict(row) for row in version.rows)
        assert _rebuilt(timeline, version.effective_on) == Counter(
            (row["구분"], row["내용"]) for row in version.rows
        )


def test_a_block_that_cannot_be_split_keeps_the_places_of_the_same_text_before() -> None:
    """`각 호`라는 말이 없어 나누지 못하는 조도, 글이 같으면 앞 판의 자리를 잇는다."""
    base = {"조문번호": "5", "조문제목": "가상"}
    intro = "① 제1호에서 제2호를 뺀 것을 남긴다."
    split = [
        _row("조", "제5조(가상)", **base),
        _row("항", intro, 항번호="①", **base),
        _row("호", "1. 연필", 항번호="①", 호번호="1.", **base),
        _row("호", "2. 공책", 항번호="①", 호번호="2.", **base),
    ]
    block = [_row("조", f"제5조(가상) {intro}1. 연필2. 공책", **base)]
    changed = [*split[:3], _row("호", "2. 지우개", 항번호="①", 호번호="2.", **base)]
    timeline = build_timeline(_years([split, block, block, split, changed]))

    later = [
        (s.place, s.change, s.valid_from) for s in timeline.spans if s.valid_from > "2020-02-01"
    ]
    assert later == [("제5조제1항제2호", "amended", "2024-02-01")]
    assert _rebuilt(timeline, "2021-02-01") == Counter((row["구분"], row["내용"]) for row in block)


def test_a_change_inside_one_block_is_placed_on_its_paragraph() -> None:
    versions = _years([_split_article(), _block_article("둘째 항을 고쳤다.")])
    timeline = build_timeline(versions)

    changed = [(s.place, s.change) for s in timeline.spans if s.valid_from == "2021-02-01"]

    assert changed == [("제1조제2항", "amended")]
    assert _rebuilt(timeline, "2021-02-01") == Counter(
        (row["구분"], row["내용"]) for row in versions[1].rows
    )


def test_collected_explanation_rows_are_left_out() -> None:
    rows = [*_split_article(), _row("제개정이유", "고친 까닭이다."), _row("개정문", "고친 글이다.")]
    version = _years([rows])[0]

    timeline = build_timeline([version])

    assert {span.kind for span in timeline.spans} == {"조", "항", "호", "목"}
    assert len(timeline.as_of("2020-02-01")) == len(rows)


def test_a_place_that_comes_back_closes_the_gone_span() -> None:
    first = _article(1, "목적", "첫 글이다.") + _article(2, "정의", "둘째 글이다.")
    again = _article(1, "목적", "첫 글이다.") + _article(2, "벌칙", "아주 다른 글이다.")
    timeline = build_timeline(_years([first, _article(1, "목적", "첫 글이다."), again]))

    for place in ("제2조", "제2조제1항"):
        spans = sorted((s for s in timeline.spans if s.place == place), key=lambda s: s.valid_from)
        assert all(a.valid_to < b.valid_from for a, b in pairwise(spans))


def test_random_law_spans_rebuild_each_version() -> None:
    for seed in (7, 42, 2026):
        versions = _random_versions(seed)
        timeline = build_timeline(versions)
        for version in versions:
            assert _rebuilt(timeline, version.effective_on) == Counter(
                (row["구분"], row["내용"]) for row in version.rows
            )
