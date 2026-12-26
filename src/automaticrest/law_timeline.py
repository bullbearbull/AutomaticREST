"""법령의 여러 판을 조문마다의 유효 기간으로 바꾼다."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

__all__ = ["LawVersion", "Span", "Timeline", "Variant", "build_timeline"]

OPEN_END = "2999-12-31"
_ONE_DAY = timedelta(days=1)
_KINDS = ("제목", "조", "항", "호", "목", "부칙")
_SUB_KINDS = ("항", "호", "목")
#: 수집 파일에 함께 있는, 조문이 아닌 설명 글이다. 시간표에는 넣지 않는다.
_PLAIN_KINDS = ("제개정이유", "개정문")
# 개정·신설·시행일 표시는 글의 뜻을 바꾸지 않는다.
_MARK = re.compile(r"<[^>]*(?:개정|신설|삭제|이동)[^>]*>|\[[^\]]*(?:개정|신설|시행일|삭제)[^\]]*\]")
_SPACE = re.compile(r"\s+")
# 같은 가운뎃점이 판마다 다른 글자로 온다. 견줄 때만 하나로 본다.
_DOTS = str.maketrans(dict.fromkeys("\u318d\u2027\u2022\u2219\u22c5\u30fb\uff65", "\u00b7"))
_FUTURE_NOTE = re.compile(r"\[시행일:\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\]")
_ARTICLE_PREFIX = re.compile(r"^제\d+조(?:의\d+)?(?:\([^)]*\))?")
_SUB_PREFIX = re.compile(r"^(?:[①-⑳]|제?\d+(?:의\d+)?(?:항|호)?\.?|[가-힣]\.)")
_HEADING_PLACE = re.compile(r"^(제\d+[편장절관])")
_CIRCLED = {chr(0x2460 + i): i + 1 for i in range(20)}
_NUMBER = re.compile(r"(\d+)(?:의(\d+))?")
_DIGITS = re.compile(r"\d+")
# 한 덩어리로 온 조를 나눌 때 쓰는 번호들이다.
_ANY_MARK = re.compile(r"<[^>]*>|\[[^\]]*\]")
_HANG_AT = re.compile(r"[①-⑳]")
# 첫 호는 `말한다.1.`처럼 마침표에 붙어 오기도 한다. 날짜의 `2020.1.`은 번호가 아니다.
_HO_AT = re.compile(r"(?<!\d)(?<!\d\.)(\d{1,3})(?:의(\d{1,2}))?\.(?!\d)")
_MOK_ORDER = "가나다라마바사아자차카타파하"
#: `한다.`, `있다.`처럼 문장을 맺는 `다.`의 앞 글자 받침(ㄴ, ㄶ, ㅄ, ㅆ, ㅌ, ㅍ)이다.
_ENDING_FINALS = frozenset({4, 6, 18, 20, 25, 26})
_GONE_REASON = "다음 판에 없어 삭제된 것으로 본다."


@dataclass(frozen=True)
class LawVersion:
    """법령 한 판이다. 날짜는 `YYYY-MM-DD` 글자로 받는 것을 기본으로 한다."""

    mst: str
    effective_on: str
    promulgated_on: str
    number: str
    received_at: str
    rows: Sequence[Mapping[str, str]]


@dataclass(frozen=True)
class Variant:
    """같은 구간 안에서 표기만 달랐던 옛 글자이다."""

    valid_from: str
    valid_to: str
    text: str
    title: str


@dataclass(frozen=True)
class Span:
    """한 자리에서 한 글이 유효했던 기간이다."""

    key: str
    place: str
    kind: str
    title: str
    text: str
    valid_from: str
    valid_to: str
    change: str
    made_by: str
    previous: Span | None
    certain: bool
    reason: str
    variants: tuple[Variant, ...] = ()
    #: 이 자리가 따로 행이 아니라 조 행의 글 안에 적혀 있던 기간들(처음, 끝)이다.
    folded: tuple[tuple[str, str], ...] = ()


@dataclass
class Timeline:
    """구간 목록과, 날짜로 되돌려 볼 판들을 함께 들고 있다."""

    spans: tuple[Span, ...]
    addenda: tuple[Span, ...] = ()
    _versions: tuple[LawVersion, ...] = field(default=(), repr=False)
    _states: tuple[_State, ...] = field(default=(), repr=False)
    _known_cache: dict[str, Timeline] = field(default_factory=dict, repr=False)

    def as_of(
        self, day: str | date, known_at: str | date | datetime | None = None
    ) -> tuple[dict[str, str], ...]:
        """그날 유효한 행을 법령 차례대로 돌려준다.

        행은 받은 그대로의 복사본이다. `known_at`을 주면 그때까지 받은
        판만으로 다시 만든 시간표에서 답한다.
        """
        if known_at is not None:
            cache_key = _moment_key(known_at)
            rebuilt = self._known_cache.get(cache_key)
            if rebuilt is None:
                kept = tuple(
                    version
                    for version in self._versions
                    if _known_by(version.received_at, known_at)
                )
                rebuilt = build_timeline(kept)
                self._known_cache[cache_key] = rebuilt
            return rebuilt.as_of(day)
        wanted = _parse_day(day)
        chosen: _State | None = None
        for state in self._states:
            if state.day > wanted:
                break
            chosen = state
        if chosen is None:
            return ()
        return tuple(dict(row) for row in chosen.rows)


@dataclass
class _Unit:
    """행 하나를 자리와 함께 읽은 것이다."""

    kind: str
    place: str
    title: str
    text: str
    row: Mapping[str, str]
    path: tuple[tuple[str, int, int], ...]
    norm: str
    deleted: bool
    identity: int = -1
    folded: bool = False


@dataclass
class _Group:
    """조 하나와 그 아래 항·호·목이다."""

    number: tuple[int, int]
    units: list[_Unit]
    rows: list[Mapping[str, str]]
    act: str
    future_day: date | None = None
    move_from: tuple[int, int] | None = None
    move_to: tuple[int, int] | None = None
    key: str = ""
    # 미래 조문을 알린 판의 그때 글. 뒤의 판이 이 글을 바꾸면 예고는 확실하지 않다.
    announced_over: str | None = None
    doubtful: bool = False

    @property
    def head(self) -> _Unit:
        """조 행을 돌려준다."""
        return self.units[0]

    @property
    def full_norm(self) -> str:
        """조 전체 글을 비교용으로 이어 붙인다."""
        return "\n".join(unit.norm for unit in self.units)


@dataclass
class _State:
    """한 시행일에 유효한 판 하나이다."""

    day: date
    version: LawVersion
    rows: tuple[Mapping[str, str], ...]
    groups: list[_Group]
    headings: list[_Unit]
    addenda: list[_Unit]
    losers: tuple[LawVersion, ...] = ()
    synthetic: bool = False


@dataclass
class _Builder:
    """아직 끝나지 않았을 수 있는 구간이다."""

    key: str
    place: str
    kind: str
    title: str
    text: str
    valid_from: date
    change: str
    made_by: str
    previous: _Builder | None
    certain: bool
    reason: str
    valid_to: date | None = None
    variants: list[Variant] = field(default_factory=list)
    variant_from: date | None = None
    identity: int = -1
    span: Span | None = None
    folded: list[tuple[str, str]] = field(default_factory=list)
    folded_from: date | None = None

    def fold(self, day: date, folded: bool) -> None:
        """그날부터 따로 행인지, 조 행 안의 글인지 적는다."""
        if folded and self.folded_from is None:
            self.folded_from = day
        elif not folded and self.folded_from is not None:
            self.folded.append((self.folded_from.isoformat(), (day - _ONE_DAY).isoformat()))
            self.folded_from = None

    def finish(self) -> Span:
        """이전 구간부터 차례로 굳혀 돌려준다."""
        if self.span is not None:
            return self.span
        previous = self.previous.finish() if self.previous is not None else None
        valid_to = (self.valid_to or date(2999, 12, 31)).isoformat()
        folded = list(self.folded)
        if self.folded_from is not None:
            folded.append((self.folded_from.isoformat(), valid_to))
        self.span = Span(
            key=self.key,
            place=self.place,
            kind=self.kind,
            title=self.title,
            text=self.text,
            valid_from=self.valid_from.isoformat(),
            valid_to=valid_to,
            change=self.change,
            made_by=self.made_by,
            previous=previous,
            certain=self.certain,
            reason=self.reason,
            variants=tuple(self.variants),
            folded=tuple(folded),
        )
        return self.span


def build_timeline(versions: Sequence[LawVersion]) -> Timeline:
    """여러 판을 받아 구간 시간표를 만든다."""
    kept = tuple(versions)
    states = _states(kept)
    builder = _TimelineBuilder()
    for state in states:
        builder.add_state(state)
    return Timeline(
        spans=builder.finish_main(),
        addenda=builder.finish_addenda(),
        _versions=kept,
        _states=tuple(states),
    )


def _states(versions: tuple[LawVersion, ...]) -> list[_State]:
    """같은 날의 판들을 이긴 판 하나로 줄이고 미래 조문을 끼워 넣는다."""
    # 같은 mst·시행일의 정정은 가장 늦게 받은 것만 시간표에 쓴다.
    newest: dict[tuple[str, date], LawVersion] = {}
    for version in versions:
        slot = (version.mst, _parse_day(version.effective_on))
        old = newest.get(slot)
        if old is None or _received_key(version) >= _received_key(old):
            newest[slot] = version
    by_day: dict[date, list[LawVersion]] = {}
    for version in newest.values():
        by_day.setdefault(_parse_day(version.effective_on), []).append(version)

    states: list[_State] = []
    pending: dict[tuple[int, int], _Group] = {}
    for day in sorted(by_day):
        todays = sorted(by_day[day], key=_act_key)
        winner = todays[-1]
        losers = tuple(todays[:-1])
        # 미래 조문은 그날이 오면 먼저 시작하고, 같은 날의 실제 판이 이긴다.
        due_days = sorted(
            {
                group.future_day
                for group in pending.values()
                if group.future_day is not None and group.future_day < day
            }
        )
        for due_day in due_days:
            due = [group for group in pending.values() if group.future_day == due_day]
            states.append(_synthetic_state(states[-1], due))
            for group in due:
                del pending[group.number]
        pending = {
            number: group
            for number, group in pending.items()
            if group.future_day is not None and group.future_day > day
        }
        state, futures = _read_state(winner, day, losers)
        states.append(state)
        now = {group.number: group.full_norm for group in state.groups}
        for number, group in pending.items():
            if now.get(number) != group.announced_over:
                group.doubtful = True
        for group in futures:
            group.announced_over = now.get(group.number)
            pending[group.number] = group
    while pending:
        next_day = min(
            group.future_day for group in pending.values() if group.future_day is not None
        )
        due = [group for group in pending.values() if group.future_day == next_day]
        states.append(_synthetic_state(states[-1], due))
        for group in due:
            del pending[group.number]
    return states


def _act_key(version: LawVersion) -> tuple[date, int, str]:
    """같은 날 시행되면 공포일이 늦고 번호가 큰 법령이 이긴다."""
    return (_parse_day(version.promulgated_on), _digits(version.number), version.mst)


def _received_key(version: LawVersion) -> str:
    """받은 때를 견줄 수 있는 글자로 바꾼다."""
    return _moment_key(version.received_at) if version.received_at else ""


def _read_state(
    version: LawVersion, day: date, losers: tuple[LawVersion, ...]
) -> tuple[_State, list[_Group]]:
    """판 하나를 조 묶음과 제목·부칙으로 나눈다."""
    groups: list[_Group] = []
    headings: list[_Unit] = []
    addenda: list[_Unit] = []
    future_rows: set[int] = set()
    current: _Group | None = None
    for row in version.rows:
        kind = row.get("구분", "")
        if kind in _PLAIN_KINDS:
            continue
        if kind not in _KINDS:
            raise ValueError("행의 구분이 정해진 것과 다르다.")
        if kind == "부칙":
            addenda.append(_addendum_unit(row, version))
            current = None
            continue
        if kind == "제목":
            headings.append(_heading_unit(row))
            current = None
            continue
        number = (_digits(row.get("조문번호", "")), _digits(row.get("조문가지번호", "")))
        if kind == "조" or current is None or current.number != number:
            current = _Group(number=number, units=[], rows=[], act=str(version.number))
            groups.append(current)
        current.rows.append(row)
        current.units.append(_unit(row, kind, number))
        move_from = _move_number(row.get("조문이동이전", ""))
        move_to = _move_number(row.get("조문이동이후", ""))
        if move_from is not None:
            current.move_from = move_from
        if move_to is not None:
            current.move_to = move_to
        if kind == "조":
            current.future_day = _future_day(row, day)
    for group in groups:
        _unfold(group, day)
    futures: list[_Group] = []
    present: list[_Group] = []
    row_index = {id(row): i for i, row in enumerate(version.rows)}
    for group in groups:
        if group.future_day is not None:
            futures.append(group)
            future_rows.update(row_index[id(row)] for row in group.rows)
        else:
            present.append(group)
    rows = tuple(row for i, row in enumerate(version.rows) if i not in future_rows)
    state = _State(
        day=day,
        version=version,
        rows=rows,
        groups=present,
        headings=headings,
        addenda=addenda,
        losers=losers,
    )
    return state, futures


def _unfold(group: _Group, day: date) -> None:
    """조 행 하나에 항·호·목이 모두 적혀 있으면 자리를 나눠 읽는다.

    나눈 자리는 앞뒤 판과 견주는 데만 쓰고, 행은 받은 그대로 둔다.
    """
    if len(group.units) != 1 or group.head.kind != "조":
        return
    row = group.head.row
    pieces = _split_block(row.get("내용", ""))
    if len(pieces) < 2:
        return
    head_text, subs = pieces[0], pieces[1:]
    head = group.head
    head.norm = _norm(head_text[2], "조")
    head.deleted = _is_deleted(head_text[2], "조")
    group.future_day = _future_day({**row, "내용": head_text[2]}, day)
    for kind, numbers, text in subs:
        piece = {**row, "항번호": "", "호번호": "", "목번호": "", **numbers, "내용": text}
        piece["구분"] = kind
        for name in ("항가지번호", "호가지번호", "목가지번호"):
            piece[name] = ""
        unit = _unit(piece, kind, group.number)
        unit.folded = True
        group.units.append(unit)


def _borrow_split(old: _Group, group: _Group) -> None:
    """한 덩어리로 온 조의 글이 앞 판과 같으면 앞 판이 나눈 자리를 그대로 쓴다.

    번호를 알아보기 어려운 조를 잘못 나눠, 바뀌지 않은 자리를 바뀐 것으로 보지 않게 한다.
    """
    if group.number != old.number or len(group.rows) != 1 or _whole(group) != _whole(old):
        return
    group.head.norm = old.head.norm
    group.head.deleted = old.head.deleted
    title = group.head.title
    subs = [replace(unit, title=title, identity=-1, folded=True) for unit in old.units[1:]]
    group.units = [group.head, *subs]


def _whole(group: _Group) -> str:
    """조의 모든 행의 글을 이어 견줄 글로 만든다."""
    return _norm("".join(row.get("내용", "") for row in group.rows), "조")


def _split_block(text: str) -> list[tuple[str, dict[str, str], str]]:
    """한 덩어리 글을 (구분, 번호, 글) 조각으로 나눈다. 첫 조각은 조의 머리다.

    항은 원 번호에서, 호와 목은 `각 호`·`각 목`이라 적은 뒤에 차례가 맞는
    번호에서만 나눈다.
    """
    # 개정 표시 안의 날짜는 번호로 보지 않게 같은 길이로 가린다.
    plain = _ANY_MARK.sub(lambda found: "_" * len(found.group()), text)
    starts: list[tuple[int, str, dict[str, str]]] = []
    hang = ""
    bounds = [found.start() for found in _HANG_AT.finditer(plain)]
    for at, end in zip([0, *bounds], [*bounds, len(plain)], strict=True):
        if at in bounds:
            hang = plain[at]
            starts.append((at, "항", {"항번호": hang}))
        else:
            hang = ""
        starts.extend(_split_ho(plain, at, end, hang))
    head = text[: starts[0][0] if starts else len(text)]
    pieces: list[tuple[str, dict[str, str], str]] = [("조", {}, head)]
    for index, (at, kind, numbers) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
        pieces.append((kind, numbers, text[at:end]))
    return pieces


def _split_ho(plain: str, at: int, end: int, hang: str) -> list[tuple[int, str, dict[str, str]]]:
    """항 하나(또는 조) 안의 호와 목이 시작하는 자리를 찾는다."""
    intro = plain.find("각 호", at, end)
    if intro < 0:
        return []
    found: list[tuple[int, str, str]] = []
    main, branch = 0, 1
    for match in _HO_AT.finditer(plain, intro, end):
        number, extra = int(match.group(1)), int(match.group(2) or 1)
        following = number == main + 1 and match.group(2) is None
        branched = number == main and match.group(2) is not None and extra > branch
        if following or branched:
            main, branch = number, extra
            found.append((match.start(), "호", match.group()))
    out: list[tuple[int, str, dict[str, str]]] = []
    for index, (start, kind, label) in enumerate(found):
        stop = found[index + 1][0] if index + 1 < len(found) else end
        ho = {"항번호": hang, "호번호": label}
        out.append((start, kind, ho))
        moks = _split_mok(plain, start, stop)
        out.extend((where, "목", {**ho, "목번호": mok}) for where, mok in moks)
    return out


def _split_mok(plain: str, at: int, end: int) -> list[tuple[int, str]]:
    """호 하나 안의 목이 시작하는 자리를 가, 나, 다 차례로 찾는다."""
    cursor = plain.find("각 목", at, end)
    if cursor < 0:
        return []
    out: list[tuple[int, str]] = []
    for syllable in _MOK_ORDER:
        label = f"{syllable}."
        where = plain.find(label, cursor, end)
        while syllable == "다" and where > 0 and _ends_sentence(plain[where - 1]):
            where = plain.find(label, where + 1, end)
        if where < 0:
            break
        out.append((where, label))
        cursor = where + len(label)
    return out


def _ends_sentence(before: str) -> bool:
    """이 글자 뒤의 `다.`가 번호가 아니라 문장의 끝인지 본다."""
    if before in "이니하":
        return True
    return "가" <= before <= "힣" and (ord(before) - ord("가")) % 28 in _ENDING_FINALS


def _synthetic_state(base: _State, futures: list[_Group]) -> _State:
    """미래 조문이 시작되는 날의 판을 앞 판에서 만든다."""
    groups = list(base.groups)
    rows = list(base.rows)
    for future in futures:
        old_at = next((i for i, group in enumerate(groups) if group.number == future.number), None)
        if old_at is None:
            at = next(
                (i for i, group in enumerate(groups) if group.number > future.number),
                len(groups),
            )
            groups.insert(at, future)
            rows = _insert_rows(rows, future)
        else:
            groups[old_at] = future
            rows = _replace_rows(rows, future)
    return _State(
        day=futures[0].future_day or base.day,
        version=base.version,
        rows=tuple(rows),
        groups=groups,
        headings=base.headings,
        addenda=base.addenda,
        synthetic=True,
    )


def _row_number(row: Mapping[str, str]) -> tuple[int, int] | None:
    """행이 속한 조 번호를 돌려준다."""
    if row.get("구분", "") not in ("조", *_SUB_KINDS):
        return None
    return (_digits(row.get("조문번호", "")), _digits(row.get("조문가지번호", "")))


def _replace_rows(rows: list[Mapping[str, str]], future: _Group) -> list[Mapping[str, str]]:
    """같은 조의 옛 행을 미래 행으로 바꾼다."""
    out: list[Mapping[str, str]] = []
    placed = False
    for row in rows:
        if _row_number(row) == future.number:
            if not placed:
                out.extend(future.rows)
                placed = True
            continue
        out.append(row)
    if not placed:
        out.extend(future.rows)
    return out


def _insert_rows(rows: list[Mapping[str, str]], future: _Group) -> list[Mapping[str, str]]:
    """새 조의 행을 번호 차례에 끼워 넣는다."""
    out: list[Mapping[str, str]] = []
    placed = False
    for row in rows:
        number = _row_number(row)
        if not placed and (
            row.get("구분", "") == "부칙" or (number is not None and number > future.number)
        ):
            out.extend(future.rows)
            placed = True
        out.append(row)
    if not placed:
        out.extend(future.rows)
    return out


class _TimelineBuilder:
    """판을 차례로 견주어 구간을 쌓는다."""

    def __init__(self) -> None:
        """빈 시간표를 준비한다."""
        self.builders: list[_Builder] = []
        self.addendum_builders: list[_Builder] = []
        self.active: dict[int, _Builder] = {}
        self.active_addenda: dict[int, _Builder] = {}
        self.prev_groups: list[_Group] = []
        self.prev_headings: list[_Unit] = []
        self.prev_addenda: list[_Unit] = []
        self.uncertain: list[_Builder] = []
        self.next_identity = 0
        self.next_key = 0
        self.started = False

    def _identity(self) -> int:
        """새 이어짐 번호를 준다."""
        self.next_identity += 1
        return self.next_identity

    def _key(self, prefix: str) -> str:
        """새 안정 이름을 준다."""
        self.next_key += 1
        return f"{prefix}-{self.next_key}"

    def add_state(self, state: _State) -> None:
        """판 하나를 앞 판과 견주어 구간에 반영한다."""
        for builder in self.uncertain:
            if builder.valid_to is None:
                builder.valid_to = state.day - _ONE_DAY
        self.uncertain = []
        self._headings(state)
        self._articles(state)
        self._addenda(state)
        if state.losers:
            self._losers(state)
        for group in state.groups:
            if group.doubtful:
                for unit in group.units:
                    self._mark_uncertain(
                        unit, state, "예고 뒤에 다른 판이 조를 고쳐 확실하지 않다."
                    )
        for group in state.groups:
            for unit in group.units:
                current = self.active.get(unit.identity)
                if current is not None:
                    current.fold(state.day, unit.folded)
        self.prev_groups = state.groups
        self.prev_headings = state.headings
        self.prev_addenda = state.addenda
        self.started = True

    def finish_main(self) -> tuple[Span, ...]:
        """본문 구간을 시작일 차례로 굳힌다."""
        ordered = sorted(self.builders, key=lambda item: (item.valid_from, item.key, item.place))
        return tuple(builder.finish() for builder in ordered)

    def finish_addenda(self) -> tuple[Span, ...]:
        """부칙 구간을 따로 굳힌다."""
        ordered = sorted(self.addendum_builders, key=lambda item: (item.valid_from, item.key))
        return tuple(builder.finish() for builder in ordered)

    def _headings(self, state: _State) -> None:
        """제목은 같은 글부터, 남은 것은 차례대로 잇는다."""
        prev = list(self.prev_headings)
        pairs: dict[int, _Unit] = {}
        for unit in state.headings:
            match: _Unit | None = next((old for old in prev if old.norm == unit.norm), None)
            if match is not None:
                pairs[id(unit)] = match
                prev.remove(match)
        rest = [unit for unit in state.headings if id(unit) not in pairs]
        for unit, paired in zip(rest, prev, strict=False):
            pairs[id(unit)] = paired
        matched = {id(paired) for paired in pairs.values()}
        for unit in state.headings:
            paired_unit = pairs.get(id(unit))
            if paired_unit is None:
                unit.identity = self._identity()
                self._open(unit, state, self._key("제목"), "new", None, True)
            else:
                unit.identity = paired_unit.identity
                self._transition(
                    paired_unit, unit, state, self._builder_of(paired_unit), True, False
                )
        for paired in self.prev_headings:
            if id(paired) not in matched:
                self._gone(paired, state)

    def _articles(self, state: _State) -> None:
        """조를 이동 표시, 같은 번호, 같은 글 차례로 잇는다."""
        prev_by_number = {group.number: group for group in self.prev_groups}
        prev_move_to = {
            group.move_to: group.number for group in self.prev_groups if group.move_to is not None
        }
        links: dict[int, tuple[_Group, bool]] = {}
        used: set[int] = set()
        for group in state.groups:
            source = group.move_from
            if source is None:
                source = prev_move_to.get(group.number)
            if source is not None and source in prev_by_number:
                old = prev_by_number[source]
                if id(old) not in used:
                    links[id(group)] = (old, True)
                    used.add(id(old))
        for group in state.groups:
            if id(group) in links:
                continue
            same: _Group | None = prev_by_number.get(group.number)
            if same is not None and id(same) not in used:
                links[id(group)] = (same, True)
                used.add(id(same))
        # 새 번호에 사라진 조와 똑같은 글이 있으면 옮긴 것으로 보되 확실하지 않다.
        gone_by_text: dict[str, list[_Group]] = {}
        for old in self.prev_groups:
            if id(old) not in used and not old.head.deleted:
                gone_by_text.setdefault(old.full_norm, []).append(old)
        for group in state.groups:
            if id(group) in links or group.number in prev_by_number:
                continue
            if group.head.deleted:
                continue
            candidates = gone_by_text.get(group.full_norm)
            if candidates:
                old = candidates.pop(0)
                links[id(group)] = (old, False)
                used.add(id(old))
        for group in state.groups:
            link = links.get(id(group))
            if link is None:
                group.key = self._key("조문")
                for unit in group.units:
                    unit.identity = self._identity()
                    change = "deleted" if unit.deleted else "new"
                    self._open(unit, state, group.key, change, None, True, group.act)
            else:
                old, certain = link
                group.key = old.key
                self._group_units(old, group, state, certain)
        for old in self.prev_groups:
            if id(old) not in used:
                for unit in old.units:
                    self._gone(unit, state)

    def _group_units(self, old: _Group, group: _Group, state: _State, certain: bool) -> None:
        """이어진 조 안에서 항·호·목을 잇는다."""
        _borrow_split(old, group)
        old_head, head = old.head, group.head
        head.identity = old_head.identity
        self._transition(
            old_head, head, state, self._builder_of(old_head), certain, True, group.act
        )
        prev_subs = list(old.units[1:])
        pairs: dict[int, tuple[_Unit, bool]] = {}
        # 같은 번호에 같은 글, 새 번호에 같은 글, 같은 번호 차례로 잇는다.
        for unit in group.units[1:]:
            match = next(
                (
                    item
                    for item in prev_subs
                    if item.kind == unit.kind and item.path == unit.path and item.norm == unit.norm
                ),
                None,
            )
            if match is not None:
                pairs[id(unit)] = (match, True)
                prev_subs.remove(match)
        for unit in group.units[1:]:
            if id(unit) in pairs:
                continue
            match = next(
                (item for item in prev_subs if item.kind == unit.kind and item.norm == unit.norm),
                None,
            )
            if match is not None:
                pairs[id(unit)] = (match, True)
                prev_subs.remove(match)
        for unit in group.units[1:]:
            if id(unit) in pairs:
                continue
            match = next(
                (item for item in prev_subs if item.kind == unit.kind and item.path == unit.path),
                None,
            )
            if match is not None:
                pairs[id(unit)] = (match, True)
                prev_subs.remove(match)
        for unit in group.units[1:]:
            pair = pairs.get(id(unit))
            if pair is None:
                unit.identity = self._identity()
                change = "deleted" if unit.deleted else "new"
                self._open(unit, state, group.key, change, None, certain, group.act)
            else:
                old_unit, unit_certain = pair
                unit.identity = old_unit.identity
                self._transition(
                    old_unit,
                    unit,
                    state,
                    self._builder_of(old_unit),
                    certain and unit_certain,
                    False,
                    group.act,
                )
        for old_unit in prev_subs:
            self._gone(old_unit, state)

    def _addenda(self, state: _State) -> None:
        """부칙은 법령마다 따로 두고 끝나지 않게 한다."""
        prev = list(self.prev_addenda)
        pairs: dict[int, _Unit] = {}
        for unit in state.addenda:
            match = next(
                (old for old in prev if old.place == unit.place and old.norm == unit.norm),
                None,
            )
            if match is not None:
                pairs[id(unit)] = match
                prev.remove(match)
        for unit in state.addenda:
            if id(unit) in pairs:
                continue
            match = next((old for old in prev if old.place == unit.place), None)
            if match is not None:
                pairs[id(unit)] = match
                prev.remove(match)
        for unit in state.addenda:
            old = pairs.get(id(unit))
            if old is None:
                # 앞 판에 없던 부칙도, 더 옛 판의 같은 부칙이면 그 구간을 잇는다.
                known = next(
                    (
                        builder
                        for builder in self.addendum_builders
                        if builder.place == unit.place
                        and builder.valid_to is None
                        and _norm(builder.text, builder.kind) == unit.norm
                    ),
                    None,
                )
                if known is not None:
                    unit.identity = known.identity
                    self.active_addenda[unit.identity] = known
                    self._continue(known, unit, state)
                else:
                    unit.identity = self._identity()
                    self._open(
                        unit,
                        state,
                        self._key("부칙"),
                        "new",
                        None,
                        True,
                        unit.row.get("부칙공포번호", "") or str(state.version.number),
                        addendum=True,
                    )
            else:
                unit.identity = old.identity
                builder = self.active_addenda.get(unit.identity)
                if builder is None:
                    builder = self._builder_of(old)
                if old.norm == unit.norm and old.title == unit.title:
                    self._continue(builder, unit, state)
                else:
                    self._replace(builder, unit, state, "amended", True, addendum=True)
        # 부칙은 다음 판에 없어도 닫지 않는다.

    def _losers(self, state: _State) -> None:
        """같은 날 진 판의 변경이 이긴 판에 없으면 확실하지 않다고 적는다."""
        reason = "같은 날 다른 법령의 변경이 이긴 판에 없어 확실하지 않다."
        prev_places = {
            (unit.place, unit.kind): unit for group in self.prev_groups for unit in group.units
        }
        # prev_groups는 이미 이긴 판으로 바뀌기 전이라 앞 판을 가리킨다.
        winner_places = {
            (unit.place, unit.kind): unit for group in state.groups for unit in group.units
        }
        for loser in state.losers:
            loser_state, futures = _read_state(loser, _parse_day(loser.effective_on), ())
            announced = {group.number for group in futures}
            loser_places = {
                (unit.place, unit.kind): unit
                for group in loser_state.groups
                for unit in group.units
            }
            changed = [
                unit
                for place, unit in loser_places.items()
                if place not in prev_places or prev_places[place].norm != unit.norm
            ]
            for group in self.prev_groups:
                if group.number in announced:
                    continue
                for unit in group.units:
                    place = (unit.place, unit.kind)
                    kept = winner_places.get(place)
                    # 진 판이 뺀 자리를 이긴 판이 그대로 두었다.
                    if place not in loser_places and kept is not None:
                        self._mark_uncertain(kept, state, reason)
            for unit in changed:
                winner = winner_places.get((unit.place, unit.kind))
                if winner is not None and winner.norm == unit.norm:
                    continue
                if winner is not None:
                    self._mark_uncertain(winner, state, reason)
                else:
                    builder = _Builder(
                        key=self._key("조문"),
                        place=unit.place,
                        kind=unit.kind,
                        title=unit.title,
                        text=unit.text,
                        valid_from=state.day,
                        change="deleted" if unit.deleted else "new",
                        made_by=str(loser.number),
                        previous=None,
                        certain=False,
                        reason=reason,
                        variant_from=state.day,
                    )
                    self.builders.append(builder)
                    self.uncertain.append(builder)

    def _mark_uncertain(self, unit: _Unit, state: _State, reason: str) -> None:
        """이긴 판의 자리를 확실하지 않다고 표시한다."""
        builder = self.active.get(unit.identity)
        if builder is None:
            return
        if builder.valid_from == state.day:
            builder.certain = False
            builder.reason = reason
            return
        if not builder.certain and builder.reason == reason:
            return
        builder.valid_to = state.day - _ONE_DAY
        split = _Builder(
            key=builder.key,
            place=builder.place,
            kind=builder.kind,
            title=builder.title,
            text=builder.text,
            valid_from=state.day,
            change="amended",
            made_by=str(state.version.number),
            previous=builder,
            certain=False,
            reason=reason,
            variant_from=state.day,
            identity=unit.identity,
        )
        self.builders.append(split)
        self.active[unit.identity] = split

    def _builder_of(self, unit: _Unit) -> _Builder:
        """앞 단위의 현재 구간을 찾는다."""
        builder = self.active.get(unit.identity) or self.active_addenda.get(unit.identity)
        if builder is None:
            raise ValueError("앞 구간의 이어짐이 끊겼다.")
        return builder

    def _open(
        self,
        unit: _Unit,
        state: _State,
        key: str,
        change: str,
        previous: _Builder | None,
        certain: bool,
        act: str | None = None,
        *,
        addendum: bool = False,
    ) -> _Builder:
        """새 구간을 연다."""
        if change == "deleted":
            reason = "삭제라고 적혀 있다."
        elif not self.started and previous is None:
            reason = "처음 실린 글이다."
        elif state.synthetic:
            reason = "정해진 시행일에 새 글이 시작된다."
        else:
            reason = "새로 실린 글이다."
        builder = _Builder(
            key=key,
            place=unit.place,
            kind=unit.kind,
            title=unit.title,
            text=unit.text,
            valid_from=state.day,
            change=change,
            made_by=act if act is not None else str(state.version.number),
            previous=previous,
            certain=certain,
            reason=reason,
            variant_from=state.day,
            identity=unit.identity,
        )
        if addendum:
            self.addendum_builders.append(builder)
            self.active_addenda[unit.identity] = builder
        else:
            self._close_gone(unit, state)
            self.builders.append(builder)
            self.active[unit.identity] = builder
        return builder

    def _close_gone(self, unit: _Unit, state: _State) -> None:
        """같은 자리에 새 글이 오면, 사라진 것으로 열어 둔 구간을 닫는다."""
        for identity, old in list(self.active.items()):
            if (
                old.change == "deleted"
                and old.reason == _GONE_REASON
                and old.place == unit.place
                and old.kind == unit.kind
                and old.valid_from < state.day
            ):
                old.valid_to = state.day - _ONE_DAY
                del self.active[identity]

    def _replace(
        self,
        builder: _Builder,
        unit: _Unit,
        state: _State,
        change: str,
        certain: bool,
        act: str | None = None,
        *,
        addendum: bool = False,
    ) -> _Builder:
        """앞 구간을 닫고 새 구간을 연다."""
        builder.valid_to = state.day - _ONE_DAY
        if change == "deleted":
            reason = "삭제라고 적혀 있다."
        elif change == "moved" and not certain:
            reason = "같은 글이 새 번호로 옮긴 것으로 본다."
        elif change == "moved":
            reason = "번호가 바뀌었다."
        elif state.synthetic:
            reason = "정해진 시행일에 새 글이 시작된다."
        elif builder.change == "deleted":
            reason = "삭제 뒤에 다시 실렸다."
        else:
            reason = "글자가 바뀌었다."
        new = _Builder(
            key=builder.key,
            place=unit.place,
            kind=unit.kind,
            title=unit.title,
            text=unit.text,
            valid_from=state.day,
            change=change,
            made_by=act if act is not None else str(state.version.number),
            previous=builder,
            certain=certain,
            reason=reason,
            variant_from=state.day,
            identity=unit.identity,
        )
        if addendum:
            self.addendum_builders.append(new)
            self.active_addenda[unit.identity] = new
        else:
            self._close_gone(unit, state)
            self.builders.append(new)
            self.active[unit.identity] = new
        return new

    def _continue(self, builder: _Builder, unit: _Unit, state: _State) -> None:
        """표기만 달라진 글은 구간을 잇고 옛 표기를 남긴다."""
        if unit.folded:
            builder.place = unit.place
            return
        if builder.text != unit.text or builder.title != unit.title:
            start = builder.variant_from or builder.valid_from
            if start < state.day:
                builder.variants.append(
                    Variant(
                        valid_from=start.isoformat(),
                        valid_to=(state.day - _ONE_DAY).isoformat(),
                        text=builder.text,
                        title=builder.title,
                    )
                )
            builder.variant_from = state.day
            builder.text = unit.text
            builder.title = unit.title
        builder.place = unit.place

    def _transition(
        self,
        old: _Unit,
        unit: _Unit,
        state: _State,
        builder: _Builder,
        certain: bool,
        is_head: bool,
        act: str | None = None,
    ) -> None:
        """이어진 단위 하나의 변화를 구간에 반영한다."""
        if unit.deleted and not old.deleted:
            self._replace(builder, unit, state, "deleted", certain, act)
        elif old.deleted and not unit.deleted:
            self._replace(builder, unit, state, "new", certain, act)
        elif old.norm == unit.norm and _norm_title(old.title) == _norm_title(unit.title):
            if old.place != unit.place:
                self._replace(builder, unit, state, "moved", certain, act)
            else:
                self._continue(builder, unit, state)
        elif old.place != unit.place and is_head:
            self._replace(builder, unit, state, "moved", certain, act)
        else:
            self._replace(builder, unit, state, "amended", certain, act)

    def _gone(self, unit: _Unit, state: _State) -> None:
        """다음 판에 없는 단위를 삭제 구간으로 남긴다."""
        builder = self.active.get(unit.identity)
        if builder is None:
            return
        if builder.change == "deleted":
            builder.valid_to = state.day - _ONE_DAY
            del self.active[unit.identity]
            return
        builder.valid_to = state.day - _ONE_DAY
        deleted = _Builder(
            key=builder.key,
            place=unit.place,
            kind=unit.kind,
            title=unit.title,
            text=unit.text,
            valid_from=state.day,
            change="deleted",
            made_by=str(state.version.number),
            previous=builder,
            certain=False,
            reason=_GONE_REASON,
            variant_from=state.day,
            identity=unit.identity,
        )
        self.builders.append(deleted)
        self.active[unit.identity] = deleted


def _unit(row: Mapping[str, str], kind: str, number: tuple[int, int]) -> _Unit:
    """조·항·호·목 행 하나를 읽는다."""
    text = row.get("내용", "")
    path = _path(row, kind)
    return _Unit(
        kind=kind,
        place=_place(number, path),
        title=row.get("조문제목", ""),
        text=text,
        row=row,
        path=path,
        norm=_norm(text, kind),
        deleted=_is_deleted(text, kind),
    )


def _heading_unit(row: Mapping[str, str]) -> _Unit:
    """제목 행 하나를 읽는다."""
    text = row.get("내용", "")
    match = _HEADING_PLACE.match(text.strip())
    return _Unit(
        kind="제목",
        place=match.group(1) if match else text.strip(),
        title=row.get("조문제목", ""),
        text=text,
        row=row,
        path=(),
        norm=_norm(text, "제목"),
        deleted=False,
    )


def _addendum_unit(row: Mapping[str, str], version: LawVersion) -> _Unit:
    """부칙 행 하나를 읽는다. 자리는 부칙을 낸 법령 번호로 적는다."""
    number = row.get("부칙공포번호", "") or str(version.number)
    text = row.get("내용", "")
    return _Unit(
        kind="부칙",
        place=f"부칙 제{number}호",
        title="",
        text=text,
        row=row,
        path=(),
        norm=_norm(text, "부칙"),
        deleted=False,
    )


def _path(row: Mapping[str, str], kind: str) -> tuple[tuple[str, int, int], ...]:
    """항·호·목 번호를 차례로 읽는다."""
    fields = (
        ("항", "항번호", "항가지번호"),
        ("호", "호번호", "호가지번호"),
        ("목", "목번호", "목가지번호"),
    )
    path: list[tuple[str, int, int]] = []
    for level, number_field, branch_field in fields:
        raw = row.get(number_field, "").strip()
        if raw:
            main, branch = _level_number(raw)
            branch = branch or _digits(row.get(branch_field, ""))
            path.append((level, main, branch))
        if level == kind:
            break
    return tuple(path)


def _level_number(raw: str) -> tuple[int, int]:
    """`①`, `1.`, `1의6.`, `가.` 같은 번호를 읽는다."""
    if raw and raw[0] in _CIRCLED:
        return _CIRCLED[raw[0]], 0
    match = _NUMBER.search(raw)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    # 목 번호는 가나다 차례로 센다.
    syllable = raw.rstrip(".")
    if len(syllable) == 1 and "가" <= syllable <= "힣":
        order = "가나다라마바사아자차카타파하"
        if syllable in order:
            return order.index(syllable) + 1, 0
    return 0, 0


def _place(number: tuple[int, int], path: tuple[tuple[str, int, int], ...]) -> str:
    """제4조제1항제2호가목 모양의 자리를 만든다."""
    main, branch = number
    place = f"제{main}조"
    if branch:
        place += f"의{branch}"
    syllables = "가나다라마바사아자차카타파하"
    for level, value, sub in path:
        if level == "목" and 1 <= value <= len(syllables):
            place += f"{syllables[value - 1]}목"
        else:
            place += f"제{value}{level}"
        if sub:
            place += f"의{sub}"
    return place


@lru_cache(maxsize=131072)
def _norm(text: str, kind: str) -> str:
    """띄어쓰기와 개정 표시와 앞 번호를 빼고, 같은 글자를 맞춰 견줄 글을 만든다."""
    cleaned = _same_letters(_SPACE.sub("", _MARK.sub("", text)))
    if kind == "조":
        cleaned = _ARTICLE_PREFIX.sub("", cleaned, count=1)
    elif kind in _SUB_KINDS:
        cleaned = _SUB_PREFIX.sub("", cleaned, count=1)
    return cleaned


@lru_cache(maxsize=32768)
def _norm_title(title: str) -> str:
    """제목을 띄어쓰기와 표시를 빼고 견준다."""
    return _same_letters(_SPACE.sub("", _MARK.sub("", title)))


def _same_letters(text: str) -> str:
    """모양이 같은 가운뎃점과 호환용 한자를 한 글자로 맞춘다."""
    return unicodedata.normalize("NFC", text).translate(_DOTS)


def _is_deleted(text: str, kind: str) -> bool:
    """삭제라고 적힌 글인지 본다."""
    return _norm(text, kind) == "삭제"


def _future_day(row: Mapping[str, str], effective: date) -> date | None:
    """조문시행일자나 시행일 표시가 판의 시행일보다 늦으면 그날을 준다."""
    raw = row.get("조문시행일자", "").strip()
    if raw:
        try:
            day = _parse_day(raw)
        except ValueError:
            day = None
        if day is not None and day > effective:
            return day
    match = _FUTURE_NOTE.search(row.get("내용", ""))
    if match:
        day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if day > effective:
            return day
    return None


def _move_number(raw: str) -> tuple[int, int] | None:
    """여섯 자리 이동 번호를 조 번호와 가지번호로 나눈다."""
    token = raw.strip()
    if not token:
        return None
    if len(token) == 6 and token.isdigit():
        return int(token[:4]), int(token[4:])
    match = _NUMBER.search(token)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    return None


def _digits(raw: str) -> int:
    """글자 속 첫 숫자를 읽고 없으면 0을 준다."""
    match = _DIGITS.search(raw or "")
    return int(match.group()) if match else 0


def _parse_day(value: str | date | datetime) -> date:
    """날짜를 읽는다. 모양이 다르면 값 없이 알린다."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    token = value.strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y. %m. %d.", "%Y.%m.%d"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    raise ValueError("날짜 모양이 바르지 않다.")


def _moment_key(value: str | date | datetime) -> str:
    """받은 때를 견줄 글자로 바꾼다."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value.strip().replace(" ", "T")


def _known_by(received_at: str, known_at: str | date | datetime) -> bool:
    """그때까지 받은 판인지 본다."""
    if not received_at:
        return True
    received = _moment_key(received_at)
    known = _moment_key(known_at)
    if len(known) == 10:
        return received[:10] <= known
    return _instant(received) <= _instant(known)


def _instant(token: str) -> datetime:
    """받은 때 글자를 UTC 시각으로 읽는다(시간대가 없으면 UTC로 본다)."""
    text = token[:-1] + "+00:00" if token.endswith("Z") else token
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)
