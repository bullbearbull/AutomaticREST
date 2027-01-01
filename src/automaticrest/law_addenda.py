"""법령 부칙의 글에서 적용 규칙(시행일·적용례·경과조치 등)을 읽어 낸다."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import partial

#: 규칙의 갈래 이름.
START = "start"
NEW_FROM = "new_from"
OLD_BEFORE = "old_before"
TREATED_AS = "treated_as"
GRACE = "grace"
ALSO_BEFORE = "also_before"
EXPIRES = "expires"
OTHER_LAW = "other_law"
OTHER = "other"

_PARAGRAPH_MARKS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_DURATION = re.compile(r"(\d+)\s*(년|개월|월|주|일)")
_DURATION_SEQ = re.compile(r"(?:\d+\s*(?:년|개월|월|주|일)\s*)+")
_FULL_DATE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_DOT_DATE = re.compile(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.")
_START_GAP = re.compile(
    r"(?:공포\s*(?:한\s*날|일|일로부터|한\s*날로부터)?\s*(?:부터|로부터|후)\s*|공포\s*후\s*)"
    r"((?:\d+\s*(?:년|개월|월|주|일)\s*)+)(?:이|가|이란|의)?\s*(?:경과|지난|지나|지남)"
)
_START_AFTER = re.compile(
    r"공포\s*(?:한\s*날|일)?\s*(?:부터|로부터|후|뒤)?\s*"
    r"((?:\d+\s*(?:년|개월|월|주|일)\s*)+)(?:후|뒤|부터)"
)
_START_DAY = re.compile(r"공포(?:한\s*날|일)?\s*(?:부터|로부터)")
_HEADING = re.compile(r"^부칙(?:\s*(?:<[^>]*>|\([^)]*\)))?\s*$")
_PREFIX = re.compile(r"^부칙\s*(?:<[^>]*>|\([^)]*\))\s*(?=\S)")
_BARE_PREFIX = re.compile(r"^부칙\s+(?=제\s*\d+\s*조)")
_ARTICLE = re.compile(r"^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?=\s|\(|$)")
_REFERENCE_STARTS = frozenset(
    {"및", "와", "과", "또는", "·", ",", "의", "에", "에서", "에는", "에도"}
)

#: 다른 법령을 손대는 규정인지 가리는 말들. 내용은 들여다보지 않는다.
_OTHER_LAW_TITLES = ("다른 법률", "다른 법령", "다른 법규")
_OTHER_LAW_TEXT = re.compile(
    r"다른\s*(?:법률|법령)의\s*개정|다른\s*(?:법률|법령)과의\s*관계"
    r"|다른\s*(?:법률|법령)을\s*(?:다음과\s*같이\s*)?개정"
    r"|다른\s*(?:법률|법령)에서\s*(?:종전|이전)"
)


@dataclass(frozen=True)
class AddendumRule:
    """부칙의 한 문단에서 읽어 낸 적용 규칙 하나."""

    number: str
    place: str
    title: str
    kind: str
    targets: tuple[str, ...]
    starts_on: date | None
    event: str
    until: date | None
    exception: str
    text: str
    certain: bool
    reason: str
    whole_act: bool = False
    mentions: tuple[str, ...] = ()


def read_addenda(number: str, promulgated_on: date | str, text: str) -> tuple[AddendumRule, ...]:
    """법령 하나의 부칙 글을 읽어 규칙 목록을 돌려준다."""
    act_number = _check_number(number)
    promulgated = _as_date(promulgated_on)
    if not isinstance(text, str):
        raise ValueError("부칙 글이 올바르지 않습니다.")
    articles = _articles(text)
    if not articles:
        return ()
    rules = _read_all(act_number, promulgated, articles, None)
    act_start = next(
        (
            rule.starts_on
            for rule in rules
            if rule.kind == START and rule.whole_act and rule.starts_on is not None
        ),
        None,
    )
    if act_start is not None and any(
        rule.kind in (GRACE, EXPIRES) and rule.until is None for rule in rules
    ):
        rules = _read_all(act_number, promulgated, articles, act_start)
    return tuple(rules)


def _check_number(number: object) -> str:
    """법령 번호가 빈 글이 아닌지 확인하고 다듬어 돌려준다."""
    if isinstance(number, int) and not isinstance(number, bool):
        return str(number)
    token = number.strip() if isinstance(number, str) else ""
    if not token:
        raise ValueError("법령 번호가 올바르지 않습니다.")
    return token


def _as_date(value: object) -> date:
    """공포일을 날짜로 읽는다. ISO 글과 여덟 자리 숫자 글도 받는다."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        token = value.strip()
        matched = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", token)
        if matched is None:
            matched = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", token)
        if matched is not None:
            parsed = _safe_date(int(matched.group(1)), int(matched.group(2)), int(matched.group(3)))
            if parsed is not None:
                return parsed
    raise ValueError("공포일이 올바르지 않습니다.")


def _safe_date(year: int, month: int, day: int) -> date | None:
    """없는 날짜면 None을 돌려준다."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _add_months(base: date, months: int) -> date:
    """달을 더한다. 그 달에 없는 날은 그 달의 마지막 날로 맞춘다."""
    total = base.year * 12 + base.month - 1 + months
    year, month_no = divmod(total, 12)
    month = month_no + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(base.day, last))


def _add_period(base: date, amount: int, unit: str) -> date:
    """기간을 더한 날을 돌려준다."""
    if unit == "년":
        return _add_months(base, amount * 12)
    if unit in ("개월", "월"):
        return _add_months(base, amount)
    if unit == "주":
        return base + timedelta(days=7 * amount)
    return base + timedelta(days=amount)


def _add_durations(base: date, text: str) -> date:
    """'1년 6개월'처럼 이어 적은 기간을 모두 더한 날을 돌려준다."""
    for matched in _DURATION.finditer(text):
        base = _add_period(base, int(matched.group(1)), matched.group(2))
    return base


def _inclusive_durations(base: date, text: str) -> date:
    """이어 적은 기간을 시작 날을 넣어 센 마지막 날을 돌려준다."""
    end = _add_durations(base, text)
    units = [matched.group(2) for matched in _DURATION.finditer(text)]
    if any(unit in ("년", "개월", "월") for unit in units) and end.day < base.day:
        return end
    return end - timedelta(days=1)


@dataclass(frozen=True)
class _Article:
    """부칙의 한 조(또는 조가 없는 머리 문단)."""

    place_base: str
    title: str
    heading: str
    body: str


@dataclass(frozen=True)
class _Para:
    """조 아래 한 문단(①, ② …)."""

    place: str
    title: str
    body: str


@dataclass(frozen=True)
class _Spot:
    """조·항·호·목으로 이뤄진 한 자리."""

    jo: int
    branch: int | None = None
    hang: int | None = None
    ho: int | None = None
    mok: int | None = None
    ho_branch: int | None = None

    def text(self) -> str:
        """조문 표기를 빈칸 없이 이어 돌려준다."""
        out = f"제{self.jo}조"
        if self.branch is not None:
            out += f"의{self.branch}"
        if self.hang is not None:
            out += f"제{self.hang}항"
        if self.ho is not None:
            out += f"제{self.ho}호"
            if self.ho_branch is not None:
                out += f"의{self.ho_branch}"
        if self.mok is not None:
            out += f"제{self.mok}목"
        return out

    def article(self) -> _Spot:
        """조까지만 남긴 자리를 돌려준다."""
        return _Spot(self.jo, self.branch)


@dataclass(frozen=True)
class _Token:
    """글 안에서 찾은 한 자리(범위면 여러 자리)."""

    start: int
    end: int
    spots: tuple[_Spot, ...]


@dataclass(frozen=True)
class _Scan:
    """한 문장에서 찾은 자리들과 '같은 …' 표시."""

    tokens: tuple[_Token, ...]
    same_targets: bool
    unresolved: bool


@dataclass(frozen=True)
class _View:
    """같은 조·같은 개정규정을 풀 때 보는 앞 문단의 기억."""

    last_article: _Spot | None
    last_place: _Spot | None
    last_targets: tuple[_Spot, ...]


@dataclass
class _Context:
    """한 부칙 조 안에서 이어지는 기억."""

    last_article: _Spot | None = None
    last_place: _Spot | None = None
    last_targets: tuple[_Spot, ...] = ()


@dataclass(frozen=True)
class _Read:
    """한 문장을 읽어 낸 중간 결과."""

    kind: str
    targets: tuple[str, ...]
    mentions: tuple[str, ...]
    spots: tuple[_Spot, ...]
    starts_on: date | None
    event: str
    until: date | None
    certain: bool
    reason: str
    target_spots: tuple[_Spot, ...] = ()


def _articles(text: str) -> list[_Article]:
    """부칙 글을 조별로 나눈다."""
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned: list[str] = []
    started = False
    for line in lines:
        if not line:
            continue
        if not started:
            if _HEADING.match(line) is not None:
                continue
            prefix = _PREFIX.match(line)
            if prefix is not None:
                line = line[prefix.end() :].strip()
            else:
                bare = _BARE_PREFIX.match(line)
                if bare is not None:
                    line = line[bare.end() :].strip()
            started = True
        cleaned.append(line)
    articles: list[_Article] = []
    place_base = "부칙"
    title = ""
    heading = ""
    body_lines: list[str] = []
    have_article = False
    prev_jo: int | None = None
    prev_branch: int | None = None

    def flush() -> None:
        body = "\n".join(body_lines).strip()
        heading_text = heading if have_article else ""
        if have_article or body:
            articles.append(_Article(place_base, title, heading_text, body))

    for line in cleaned:
        matched = _ARTICLE.match(line)
        if matched is not None and _next_article(matched, prev_jo, prev_branch, line):
            flush()
            jo = int(matched.group(1))
            branch_text = matched.group(2)
            branch = int(branch_text) if branch_text is not None else None
            rest = line[matched.end() :].lstrip()
            new_title = ""
            if rest.startswith("("):
                close = rest.find(")")
                if close > 0:
                    new_title = rest[1:close].strip()
                    rest = rest[close + 1 :].lstrip()
            label = f"제{jo}조" + (f"의{branch}" if branch is not None else "")
            place_base = f"부칙 {label}"
            title = new_title
            heading = line[: matched.end()] + (f"({new_title})" if new_title else "")
            body_lines = [rest] if rest else []
            have_article = True
            prev_jo, prev_branch = jo, branch
            continue
        body_lines.append(line)
    flush()
    return articles


def _next_article(
    matched: re.Match[str], prev_jo: int | None, prev_branch: int | None, line: str
) -> bool:
    """줄이 새 조의 머리인지 본다. 본문 속 '제N조 …' 인용과 가린다."""
    jo = int(matched.group(1))
    branch_text = matched.group(2)
    branch = int(branch_text) if branch_text is not None else None
    rest = line[matched.end() :].lstrip()
    if rest.startswith("("):
        return True
    sequential = prev_jo is None or (
        (branch is None and jo == prev_jo + 1)
        or (
            branch is not None
            and jo == prev_jo
            and (prev_branch is None or branch == prev_branch + 1)
        )
    )
    if not sequential:
        return False
    if rest:
        first = rest.split(maxsplit=1)[0]
        if first in _REFERENCE_STARTS:
            return False
    return True


def _paragraphs(article: _Article) -> list[_Para]:
    """한 조를 ①, ② 문단으로 나눈다. ① 이 없으면 조 전체가 한 문단이다."""
    if not article.body:
        return [_Para(article.place_base, article.title, article.heading or article.place_base)]
    body = article.body
    marks = [
        (index, _PARAGRAPH_MARKS.index(char) + 1)
        for index, char in enumerate(body)
        if char in _PARAGRAPH_MARKS
    ]
    if not marks:
        return [_Para(article.place_base, article.title, body)]
    paras: list[_Para] = []
    lead = body[: marks[0][0]].strip()
    if lead:
        paras.append(_Para(article.place_base, article.title, lead))
    for order, (position, number) in enumerate(marks):
        end = marks[order + 1][0] if order + 1 < len(marks) else len(body)
        chunk = body[position:end].strip()
        if not chunk:
            continue
        place = (
            article.place_base
            if article.place_base == "부칙"
            else f"{article.place_base}제{number}항"
        )
        paras.append(_Para(place, article.title, chunk))
    return paras


def _read_all(
    number: str, promulgated: date, articles: list[_Article], act_start: date | None
) -> list[AddendumRule]:
    """모든 조를 차례대로 읽는다."""
    rules: list[AddendumRule] = []
    for article in articles:
        context = _Context()
        for para in _paragraphs(article):
            rules.extend(_read_paragraph(number, promulgated, act_start, para, context))
    return rules


def _read_paragraph(
    number: str,
    promulgated: date,
    act_start: date | None,
    para: _Para,
    context: _Context,
) -> list[AddendumRule]:
    """한 문단을 규칙으로 만든다."""
    raw = para.body
    core = _strip_marker(raw)
    if not core:
        return []
    if _other_law_title(para.title) or _other_law_text(core):
        rule = AddendumRule(
            number=number,
            place=para.place,
            title=para.title,
            kind=OTHER_LAW,
            targets=(),
            starts_on=None,
            event="",
            until=None,
            exception="",
            text=raw,
            certain=True,
            reason=_R_OTHER_LAW,
            whole_act=True,
        )
        return [rule]
    view = _view_of(context)
    clauses = _split_clauses(core, view, promulgated, act_start)
    exception = " ".join(clause.strip() for clause in clauses if _is_proviso(clause)).strip()
    rules: list[AddendumRule] = []
    for clause in clauses:
        reading = _classify(clause, _view_of(context), promulgated, act_start)
        _remember(context, reading)
        if _is_proviso(clause) and reading.kind == OTHER:
            continue
        rules.append(_rule_from(number, para, raw, exception, reading))
    if not rules:
        reading = _classify(core, _view_of(context), promulgated, act_start)
        _remember(context, reading)
        rules.append(_rule_from(number, para, raw, exception, reading))
    return rules


def _view_of(context: _Context) -> _View:
    """기억을 읽기 전용 시야로 묶는다."""
    return _View(context.last_article, context.last_place, context.last_targets)


def _remember(context: _Context, reading: _Read) -> None:
    """다음 문단이 '같은 조' 등을 풀 수 있게 기억을 갱신한다."""
    for spot in reading.spots:
        context.last_article = spot.article()
        context.last_place = spot
    if reading.target_spots:
        context.last_targets = reading.target_spots


def _rule_from(number: str, para: _Para, raw: str, exception: str, reading: _Read) -> AddendumRule:
    """중간 결과를 공개 규칙으로 바꾼다."""
    return AddendumRule(
        number=number,
        place=para.place,
        title=para.title,
        kind=reading.kind,
        targets=reading.targets,
        starts_on=reading.starts_on,
        event=reading.event,
        until=reading.until,
        exception=exception,
        text=raw,
        certain=reading.certain,
        reason=reading.reason,
        whole_act=not reading.targets,
        mentions=reading.mentions,
    )


def _strip_marker(text: str) -> str:
    """앞에 붙은 ① 같은 문단 표시를 뗀다."""
    trimmed = text.lstrip()
    while trimmed and trimmed[0] in _PARAGRAPH_MARKS:
        trimmed = trimmed[1:].lstrip()
    return trimmed


def _strip_proviso(text: str) -> str:
    """앞에 붙은 '다만,'을 뗀다."""
    return re.sub(r"^다만\s*,?\s*", "", text).strip()


def _is_proviso(text: str) -> bool:
    """다만 문장이나 그러하지 아니하다 문장인지 본다."""
    trimmed = text.strip()
    return trimmed.startswith("다만") or "그러하지 아니하다" in trimmed


def _other_law_title(title: str) -> bool:
    """조 제목이 다른 법령을 다루는지 본다."""
    return any(cue in title for cue in _OTHER_LAW_TITLES)


def _other_law_text(text: str) -> bool:
    """글 자체가 다른 법령을 다룬다고 말하는지 본다."""
    return _OTHER_LAW_TEXT.search(text) is not None


def _split_clauses(core: str, view: _View, promulgated: date, act_start: date | None) -> list[str]:
    """한 문단을 규칙 단위 문장으로 나눈다."""
    clauses: list[str] = []
    for sentence in _sentences(core):
        trimmed = sentence.strip()
        if not trimmed:
            continue
        if _is_proviso(trimmed):
            clauses.append(trimmed)
            continue
        clauses.extend(_split_connective(trimmed, view, promulgated, act_start))
    return clauses


def _sentences(core: str) -> list[str]:
    """마침표를 기준으로 문장을 나눈다. 목록 번호와 날짜의 마침표는 넘긴다."""
    out: list[str] = []
    start = 0
    index = 0
    length = len(core)
    while index < length:
        char = core[index]
        if char == "." and (index + 1 == length or core[index + 1].isspace()):
            segment = core[start:index].strip()
            previous = core[index - 1] if index > 0 else ""
            following = _next_nonspace(core, index + 1)
            if not _is_number_dot(segment, previous, following):
                out.append(core[start : index + 1].strip())
                start = index + 1
        index += 1
    tail = core[start:].strip()
    if tail:
        out.append(tail)
    return [item for item in out if item]


def _next_nonspace(text: str, index: int) -> str:
    """index 뒤의 첫 빈칸 아닌 글자를 돌려준다."""
    while index < len(text) and text[index].isspace():
        index += 1
    return text[index] if index < len(text) else ""


def _is_number_dot(segment: str, previous: str, following: str) -> bool:
    """목록 번호나 날짜에 붙은 마침표인지 본다."""
    if not segment:
        return True
    if re.fullmatch(r"\d+", segment) is not None:
        return True
    if len(segment) == 1 and "가" <= segment <= "하":
        return True
    if re.search(r"\d{4}\.\s*\d{1,2}\.\s*\d{1,2}$", segment) is not None:
        return True
    if previous.isdigit() and following.isdigit():
        return True
    return previous.isdigit() and following in (")", ")")


def _split_connective(
    sentence: str, view: _View, promulgated: date, act_start: date | None
) -> list[str]:
    """이어 붙은 두 규칙을 '…하며,' 같은 곳에서 나눈다."""
    pieces: list[str] = []
    start = 0
    for matched in re.finditer(r",\s*", sentence):
        left = sentence[start : matched.start()].rstrip()
        if not left.endswith(("며", "고", "하되")):
            continue
        right = sentence[matched.end() :].strip()
        if not right:
            continue
        if _classify(right, view, promulgated, act_start).kind == OTHER:
            continue
        pieces.append(left)
        start = matched.end()
    tail = sentence[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces or [sentence.strip()]


def _spot_pattern(prefix: str) -> str:
    """조·가지조·항·호·목 자리를 찾는 정규식 조각을 만든다."""
    return (
        rf"제\s*(?P<{prefix}jo>\d+)\s*조"
        rf"(?:\s*의\s*(?P<{prefix}branch>\d+))?"
        rf"(?:\s*제\s*(?P<{prefix}hang>\d+)\s*항)?"
        rf"(?:\s*제\s*(?P<{prefix}ho>\d+)\s*호(?:\s*의\s*(?P<{prefix}hobranch>\d+))?)?"
        rf"(?:\s*제\s*(?P<{prefix}mok>\d+)\s*목)?"
    )


_PLACE_RE = re.compile(_spot_pattern(""))
_RANGE_RE = re.compile(
    _spot_pattern("a")
    + r"\s*(?:부터|~|\u223c|\uff5e|내지)\s*(?:"
    + _spot_pattern("b")
    + r"(?:\s*까지)?|제\s*(?P<snum>\d+)\s*(?P<sunit>항|호|목)(?:\s*까지)?)"
)
_SAME_REF = re.compile(r"같은\s*(개정규정|조|항|호|목)")
_SAME_JO_TAIL = re.compile(r"\s*제\s*(\d+)\s*(항|호|목)")
_SAME_JO_RANGE = re.compile(
    r"\s*(?:부터|~|\u223c|\uff5e|내지)\s*제\s*(\d+)\s*(항|호|목)(?:\s*까지)?"
)
_CONNECTOR = re.compile(r"^\s*(?:(?:의\s*)?(?:개정)?규정\s*)?(?:,|·|ㆍ|및|와|과|또는|내지)\s*$")
#: 자리와 `개정규정` 사이에 올 수 있는 말.
_PART_WORDS = re.compile(r"^(?:(?:단서|전단|후단|본문|각\s*호\s*외의\s*부분|각\s*호|각\s*목)\s*)+")
_OLD_PREFIX = re.compile(r"(?:종전의|종전|구|개정\s*전|같은\s*법|이전의)\s*$")


def _spot_from(match: re.Match[str], prefix: str) -> _Spot:
    """정규식에서 자리 하나를 꺼낸다."""

    def number(name: str) -> int | None:
        value = match.group(f"{prefix}{name}")
        return int(value) if value is not None else None

    return _Spot(
        jo=int(match.group(f"{prefix}jo")),
        branch=number("branch"),
        hang=number("hang"),
        ho=number("ho"),
        mok=number("mok"),
        ho_branch=number("hobranch"),
    )


def _set_unit(spot: _Spot, unit: str, number: int) -> _Spot:
    """자리의 항·호·목 하나를 바꾼 자리를 만든다."""
    if unit == "항":
        return _Spot(spot.jo, spot.branch, number)
    if unit == "호":
        return _Spot(spot.jo, spot.branch, spot.hang, number)
    return _Spot(spot.jo, spot.branch, spot.hang, spot.ho, number, spot.ho_branch)


def _spread(low: int, high: int, make: Callable[[int], _Spot]) -> list[_Spot]:
    """숫자 범위를 자리 목록으로 펼친다."""
    if high < low:
        return [make(low)]
    if high - low > 200:
        return [make(low), make(high)]
    return [make(value) for value in range(low, high + 1)]


def _expand_range(first: _Spot, last: _Spot) -> list[_Spot]:
    """두 자리 사이를 같은 단계끼리 펼친다."""
    if first.jo == last.jo:
        if (
            first.branch == last.branch
            and first.hang is not None
            and last.hang is not None
            and first.ho is None
            and last.ho is None
        ):
            return _spread(first.hang, last.hang, lambda n: _Spot(first.jo, first.branch, n))
        branched = first.ho_branch is not None or last.ho_branch is not None
        if (
            first.branch == last.branch
            and not branched
            and first.ho is not None
            and last.ho is not None
            and first.mok is None
            and last.mok is None
        ):
            return _spread(
                first.ho, last.ho, lambda n: _Spot(first.jo, first.branch, first.hang, n)
            )
        if (
            first.branch == last.branch
            and first.ho is not None
            and first.ho == last.ho
            and first.ho_branch is not None
            and last.ho_branch is not None
            and first.mok is None
            and last.mok is None
        ):
            return _spread(
                first.ho_branch,
                last.ho_branch,
                lambda n: _Spot(first.jo, first.branch, first.hang, first.ho, None, n),
            )
        if (
            first.branch is not None
            and last.branch is not None
            and first.hang == last.hang
            and first.ho == last.ho
            and first.mok == last.mok
            and first.ho_branch == last.ho_branch
        ):
            return _spread(
                first.branch,
                last.branch,
                lambda n: _Spot(first.jo, n, first.hang, first.ho, first.mok, first.ho_branch),
            )
    if (
        first.hang is None
        and last.hang is None
        and first.ho is None
        and last.ho is None
        and first.jo != last.jo
    ):
        if last.jo - first.jo > 200:
            return [first, last]
        spots = [first]
        spots.extend(_Spot(jo) for jo in range(first.jo + 1, last.jo))
        if last.branch is not None:
            spots.append(_Spot(last.jo))
        spots.append(last)
        return list(dict.fromkeys(spots))
    if first.branch is None and last.branch is None and first.hang is None and last.hang is None:
        return _spread(first.jo, last.jo, lambda n: _Spot(n))
    return [first, last]


def _expand_unit(first: _Spot, unit: str, high: int) -> list[_Spot]:
    """같은 자리의 항·호·목을 범위로 펼친다."""
    if unit == "항" and first.hang is not None:
        return _spread(first.hang, high, lambda n: _Spot(first.jo, first.branch, n))
    if unit == "호" and first.ho is not None:
        return _spread(first.ho, high, lambda n: _Spot(first.jo, first.branch, first.hang, n))
    if unit == "목" and first.mok is not None:
        return _spread(
            first.mok, high, lambda n: _Spot(first.jo, first.branch, first.hang, first.ho, n)
        )
    return []


#: 앞 자리에 이어 항·호·목만 적은 것. `제3조제1항 및 제2항`의 `제2항`이다.
_MORE = re.compile(
    r"\s*(?:,|·|ㆍ|및|와|과|또는)\s*(?P<at>제)\s*(?P<num>\d+)\s*(?P<unit>항|호|목)(?:\s*의\s*(?P<branch>\d+))?"
    r"(?:\s*부터\s*제\s*(?P<high>\d+)\s*(?P=unit)\s*까지)?"
)
_UNIT_FIELD = {"항": "hang", "호": "ho", "목": "mok"}


def _after_parens(body: str, at: int) -> int:
    """`at`에서 시작하는 괄호 묶음을 건너뛴 자리를 돌려준다. 닫히지 않으면 그대로 둔다."""
    while True:
        start = at
        while start < len(body) and body[start].isspace():
            start += 1
        if start >= len(body) or body[start] != "(":
            return at
        depth = 0
        for index in range(start, len(body)):
            depth += {"(": 1, ")": -1}.get(body[index], 0)
            if depth == 0:
                at = index + 1
                break
        else:
            return at


def _continued(body: str, tokens: list[_Token]) -> list[_Token]:
    """괄호 밖 자리마다 뒤에 이어 적은 항·호·목을 자리로 더한다."""
    taken = {token.start for token in tokens}
    added: list[_Token] = []
    for token in tokens:
        last, end = token.spots[-1], token.end
        while (more := _MORE.match(body, _after_parens(body, end))) is not None:
            unit, number = more.group("unit"), int(more.group("num"))
            if more.start("at") in taken or getattr(last, _UNIT_FIELD[unit]) is None:
                break
            high = int(more.group("high") or number)
            spots = tuple(_spread(number, high, partial(_set_unit, last, unit)))
            if unit == "호":
                branch = int(more.group("branch")) if more.group("branch") else None
                spots = tuple(replace(spot, ho_branch=branch) for spot in spots)
            added.append(_Token(more.start("at"), more.end(), spots))
            taken.add(more.start("at"))
            last, end = spots[-1], more.end()
    return [*tokens, *added]


def _outside_parens(body: str, tokens: tuple[_Token, ...]) -> list[int]:
    """괄호 밖에 있는 자리의 번호를 돌려준다. 괄호 안 자리는 대상이 아니다."""
    depth, depths = 0, []
    for char in body:
        depths.append(depth)
        depth = max(0, depth + {"(": 1, ")": -1}.get(char, 0))
    return [index for index, token in enumerate(tokens) if depths[token.start] == 0]


def _gap(body: str, start: int, end: int) -> str:
    """두 자리 사이 글에서 괄호 묶음을 뺀다."""
    return body[_after_parens(body, start) : end]


def _scan_places(body: str, view: _View) -> _Scan:
    """한 문장에서 자리 표기를 모두 찾는다."""
    tokens: list[_Token] = []
    taken: list[tuple[int, int]] = []
    same_targets = False
    unresolved = False

    def overlaps(start: int, end: int) -> bool:
        return any(start < other_end and other_start < end for other_start, other_end in taken)

    for matched in _SAME_REF.finditer(body):
        word = matched.group(1)
        if word == "개정규정":
            same_targets = True
            continue
        if word == "조":
            if view.last_article is None:
                unresolved = True
                continue
            end = matched.end()
            spot = view.last_article
            tail = _SAME_JO_TAIL.match(body, end)
            if tail is not None:
                unit, number = tail.group(2), int(tail.group(1))
                spot = _set_unit(spot, unit, number)
                end = tail.end()
                span = _SAME_JO_RANGE.match(body, end)
                if span is not None and span.group(2) == unit and int(span.group(1)) >= number:
                    high = int(span.group(1))
                    spots = tuple(_set_unit(spot, unit, n) for n in range(number, high + 1))
                    tokens.append(_Token(matched.start(), span.end(), spots))
                    taken.append((matched.start(), span.end()))
                    continue
            tokens.append(_Token(matched.start(), end, (spot,)))
            taken.append((matched.start(), end))
            continue
        if view.last_place is None:
            unresolved = True
            continue
        tokens.append(_Token(matched.start(), matched.end(), (view.last_place,)))
        taken.append((matched.start(), matched.end()))

    for matched in _RANGE_RE.finditer(body):
        if overlaps(matched.start(), matched.end()):
            continue
        first = _spot_from(matched, "a")
        if matched.group("bjo") is not None:
            expanded = _expand_range(first, _spot_from(matched, "b"))
        else:
            unit = matched.group("sunit")
            raw_high = matched.group("snum")
            expanded = _expand_unit(first, unit, int(raw_high)) if raw_high and unit else []
        if not expanded:
            continue
        tokens.append(_Token(matched.start(), matched.end(), tuple(expanded)))
        taken.append((matched.start(), matched.end()))

    for matched in _PLACE_RE.finditer(body):
        if overlaps(matched.start(), matched.end()):
            continue
        tokens.append(_Token(matched.start(), matched.end(), (_spot_from(matched, ""),)))
        taken.append((matched.start(), matched.end()))

    tokens.sort(key=lambda token: (token.start, token.end))
    tokens = sorted(_continued(body, tokens), key=lambda token: (token.start, token.end))
    return _Scan(tuple(tokens), same_targets, unresolved)


def _marks_target(body: str, token: _Token) -> bool:
    """이 자리가 규칙의 대상인지 본다."""
    before = body[max(0, token.start - 8) : token.start]
    if _OLD_PREFIX.search(before) is not None:
        return False
    after = _PART_WORDS.sub("", body[_after_parens(body, token.end) :].lstrip())
    amended = re.match(r"^(?:의\s*)?개정규정", after)
    if amended is not None:
        rest = after[amended.end() :].lstrip()
        # `…에도 불구하고 종전의 규정`은 그 개정규정을 미루는 것이라 대상이다.
        if rest.startswith("에도 불구하고"):
            return "종전" in body
        return not (rest.startswith("과") or rest.startswith("와"))
    if re.match(r"^의\s*규정\s*(?:은|는)", after) is not None:
        return True
    return re.match(r"^(?:은|는)(?=\s|$|,|\.)", after) is not None


def _token_flags(body: str, scan: _Scan) -> list[bool]:
    """이어 나열된 자리 가운데 대상인 것에 표시를 단다."""
    tokens = scan.tokens
    flags = [False] * len(tokens)
    outer = _outside_parens(body, tokens)
    index = 0
    while index < len(outer):
        end = index
        while end + 1 < len(outer):
            gap = _gap(body, tokens[outer[end]].end, tokens[outer[end + 1]].start)
            if _CONNECTOR.match(gap) is None:
                break
            end += 1
        group = outer[index : end + 1]
        if any(_marks_target(body, tokens[position]) for position in group):
            for position in group:
                flags[position] = True
        index = end + 1
    return flags


def _classify(clause: str, view: _View, promulgated: date, act_start: date | None) -> _Read:
    """한 문장을 읽어 갈래·대상·날짜를 정한다."""
    core = _strip_marker(clause).strip()
    body = _strip_proviso(core)
    if not body:
        return _Read(OTHER, (), (), (), None, "", None, False, _R_OTHER)
    if _other_law_text(body):
        return _Read(OTHER_LAW, (), (), (), None, "", None, True, _R_OTHER_LAW)
    scan = _scan_places(body, view)
    flags = _token_flags(body, scan)
    target_spots: list[_Spot] = []
    mention_spots: list[_Spot] = []
    for token, flagged in zip(scan.tokens, flags, strict=True):
        for spot in token.spots:
            if flagged:
                target_spots.append(spot)
            else:
                mention_spots.append(spot)
    unresolved = scan.unresolved
    if scan.same_targets:
        if view.last_targets:
            target_spots = [*view.last_targets, *target_spots]
        else:
            unresolved = True
    kept_targets = tuple(dict.fromkeys(target_spots))
    target_set = set(kept_targets)
    kept_mentions = tuple(spot for spot in dict.fromkeys(mention_spots) if spot not in target_set)
    targets = tuple(spot.text() for spot in kept_targets)
    mentions = tuple(spot.text() for spot in kept_mentions)
    spots = tuple(spot for token in scan.tokens for spot in token.spots)

    def make(
        kind: str,
        *,
        starts_on: date | None = None,
        event: str = "",
        until: date | None = None,
        certain: bool = True,
        reason: str,
    ) -> _Read:
        if unresolved and certain:
            certain = False
            reason = _R_UNRESOLVED
        applies = kind in (NEW_FROM, OLD_BEFORE, ALSO_BEFORE, TREATED_AS)
        missed = not kept_targets and (bool(spots) or "개정규정" in body)
        if applies and certain and (scan.same_targets or missed):
            certain = False
            reason = _R_TARGETS_UNSURE
        return _Read(
            kind, targets, mentions, spots, starts_on, event, until, certain, reason, kept_targets
        )

    if _looks_grace(body):
        until = _grace_until(body, act_start)
        if until is not None:
            return make(GRACE, until=until, reason=_R_GRACE)
        if act_start is None:
            return make(GRACE, certain=False, reason=_R_GRACE_NO_START)
        return make(GRACE, certain=False, reason=_R_GRACE_NO_SPAN)

    if _looks_expires(body):
        until = _expires_until(body, act_start, promulgated)
        if until is not None:
            return make(EXPIRES, until=until, reason=_R_EXPIRES)
        return make(EXPIRES, certain=False, reason=_R_EXPIRES_BAD)

    if "시행한다" in body or "시행하되" in body:
        starts = _start_day(body, promulgated)
        if starts is not None:
            return make(START, starts_on=starts, reason=_R_START)
        return make(OTHER, certain=False, reason=_R_START_BAD)

    if _looks_also_before(body):
        return make(ALSO_BEFORE, event=_also_event(body), reason=_R_ALSO_BEFORE)

    if _NEW_TIMING.search(body) is not None and "적용" in body:
        return make(NEW_FROM, event=_new_event(body), reason=_R_NEW_FROM)

    if _looks_treated_as(body):
        return make(TREATED_AS, event=_subject_event(body), reason=_R_TREATED_AS)

    if _looks_old_before(body):
        return make(OLD_BEFORE, event=_old_event(body), reason=_R_OLD_BEFORE)

    # 아래 둘은 말투로 짐작하는 것이라 확실하지 않다고 둔다.
    if "개정규정" in body and "부터 적용" in body:
        return make(NEW_FROM, event=_bare_event(body), certain=False, reason=_R_GUESS_NEW)
    if _OLD_TIMING.search(body) is not None and _NOT_APPLIED.search(body) is not None:
        return make(OLD_BEFORE, event=_old_event(body), certain=False, reason=_R_GUESS_OLD)

    return make(OTHER, certain=False, reason=_R_OTHER)


def _looks_grace(body: str) -> bool:
    """유예 기간을 주는 문장인지 본다."""
    if _DURATION.search(body) is None:
        return False
    if ("시행일부터" in body or "시행일로부터" in body) and ("이내" in body or "까지" in body):
        return True
    if "까지는" in body and any(word in body for word in ("적합", "갖추", "갖춘", "허용")):
        return True
    return (
        ("시행 후" in body or "시행 이후" in body)
        and "이내" in body
        and any(word in body for word in ("적합", "갖추", "갖춘"))
    )


def _grace_until(body: str, act_start: date | None) -> date | None:
    """유예 기간의 끝 날을 계산한다."""
    if act_start is None:
        return None
    matched = _DURATION_SEQ.search(body)
    if matched is None:
        return None
    return _inclusive_durations(act_start, matched.group(0))


def _looks_expires(body: str) -> bool:
    """효력이 끝나는 날을 정한 문장인지 본다."""
    if "효력" not in body:
        return False
    return any(word in body for word in ("가진다", "갖는다", "가지며", "효력이 있다", "상실"))


def _expires_until(body: str, act_start: date | None, promulgated: date) -> date | None:
    """효력이 끝나는 날을 계산한다."""
    dates = [*_FULL_DATE.finditer(body), *_DOT_DATE.finditer(body)]
    for dated in dates:
        if body[dated.end() :].lstrip().startswith("까지"):
            return _safe_date(int(dated.group(1)), int(dated.group(2)), int(dated.group(3)))
    if dates:
        return None
    matched = _DURATION_SEQ.search(body)
    if matched is None:
        return None
    base: date | None = None
    if "시행일부터" in body or "시행일로부터" in body:
        base = act_start
    elif "공포" in body:
        base = promulgated
    if base is None:
        return None
    if any(word in body for word in ("경과한 날", "지난 날", "지나")):
        return _add_durations(base, matched.group(0)) + timedelta(days=1)
    return _inclusive_durations(base, matched.group(0))


def _start_day(body: str, promulgated: date) -> date | None:
    """시행일을 계산한다."""
    dates = [*_FULL_DATE.finditer(body), *_DOT_DATE.finditer(body)]
    for dated in dates:
        if body[dated.end() :].lstrip().startswith("부터"):
            return _safe_date(int(dated.group(1)), int(dated.group(2)), int(dated.group(3)))
    if dates:
        return None
    matched = _START_GAP.search(body)
    if matched is not None:
        return _add_durations(promulgated, matched.group(1)) + timedelta(days=1)
    after = _START_AFTER.search(body)
    if after is not None:
        return _add_durations(promulgated, after.group(1))
    if _START_DAY.search(body) is not None:
        return promulgated
    return None


_ALSO_APPLIES = re.compile(r"(?:에도|에\s*대해서도|에\s*대하여도)\s*(?:이를\s*)?적용")


def _looks_also_before(body: str) -> bool:
    """시행 당시 진행 중인 사건에도 적용하는 문장인지 본다."""
    if re.search(r"시행일?\s*당시", body) is None:
        return False
    return _ALSO_APPLIES.search(body) is not None


def _looks_treated_as(body: str) -> bool:
    """시행 당시의 사실을 정해진 것으로 보는 문장인지 본다."""
    return _TREATED.search(body) is not None


def _looks_old_before(body: str) -> bool:
    """시행 전 사실에 종전 규정을 따르게 하는 문장인지 본다."""
    if not any(cue in body for cue in _OLD_CUES):
        return False
    if not any(word in body for word in ("따른다", "의한다", "따르게", "따라", "예에")):
        return False
    return any(cue in body for cue in _OLD_TIMES)


_NEW_TIMING = re.compile(
    r"(?:이\s*법\s*)?(?:시행일?\s*이후\s*최초로|시행일?\s*이후|시행\s*후\s*최초로"
    r"|시행\s*후(?=\s+\D)|시행된\s*날\s*이후)"
)
_ALSO_TIMING = re.compile(r"(?:이\s*법\s*)?시행일?\s*당시")
_OLD_TIMING = re.compile(r"(?:이\s*법\s*)?시행일?\s*전")
_TREATED = re.compile(
    r"(?:것으로|것으로서|으로|로)\s*(?:본다|보며|보고(?=\s|,|$)|간주한다|의제한다)"
)
_OLD_CUES = ("종전의 규정", "종전 규정", "종전의 예", "종전의 법", "종전의 조", "이전의 규정")
_OLD_TIMES = (
    "시행 전",
    "시행일 전",
    "시행 당시",
    "개정 전",
    "전의 위반",
    "전에 한",
    "전에 체결",
    "전에 발생",
    "전에 받",
    "전에 있",
    "전에 등록",
    "전에 허가",
)
_LEAD_PLACE = re.compile(_spot_pattern("lead") + r"\s*(?:에\s*따른|에\s*의한|의)\s+")
_TOPIC = re.compile(r"(?:은|는)\s")
_ADNOMINAL = (
    "것",
    "자",
    "날",
    "때",
    "경우",
    "사람",
    "기관",
    "법인",
    "사항",
    "내용",
    "곳",
    "데",
    "중",
    "규정",
    "기간",
    "업무",
    "행위",
    "조",
    "항",
    "호",
    "목",
)
_TIMING_HEAD = re.compile(
    r"^(?:이\s*법\s*)?(?:시행일?\s*당시|시행\s*이후|시행\s*후\s*최초로|시행\s*전)\s*"
)


def _drop_leading_mentions(event: str) -> str:
    """조건구 앞에 붙은 '제N조에 따른' 같은 곳 표기를 뗀다."""
    while True:
        matched = _LEAD_PLACE.match(event)
        if matched is None:
            break
        rest = event[matched.end() :].strip()
        if not rest:
            break
        event = rest
    return event


def _cut_after(body: str, position: int, stops: tuple[str, ...], tail: str = "") -> str:
    """position 뒤에서 stops 가운데 가장 먼저 오는 말 앞까지 잘라 돌려준다."""
    rest = body[position:]
    cut = len(rest)
    for stop in stops:
        found = rest.find(stop)
        if 0 <= found < cut:
            cut = found
    if cut == len(rest) and tail:
        found = rest.find(tail)
        if found >= 0:
            cut = found
    return rest[:cut].strip(" ,")


def _trim_particle(event: str) -> str:
    """조건구 끝에 남은 조사를 뗀다."""
    for _ in range(2):
        for suffix in ("부터", "에도", "에는", "에"):
            if event.endswith(suffix):
                event = event[: -len(suffix)].strip(" ,")
                break
        else:
            break
    return event


def _new_event(body: str) -> str:
    """시행 이후 적용례의 조건구를 잘라 낸다."""
    matched = _NEW_TIMING.search(body)
    if matched is None:
        return ""
    stops = (
        "부터 적용",
        "에도 적용",
        "에 적용",
        "에 대하여 적용",
        "에 대해 적용",
        "에는",
        "에 대하여는",
        "에 대해서는",
    )
    event = _cut_after(body, matched.end(), stops, tail="적용한다")
    event = _trim_particle(event)
    event = re.sub(r"^최초로\s+", "", event)
    return _drop_leading_mentions(event)


_NOT_APPLIED = re.compile(r"개정규정[을를]\s*적용하지\s*아니한다")


def _bare_event(body: str) -> str:
    """시행 시점 없이 적은 적용례의 조건구를 잘라 낸다."""
    matched = re.search(r"개정규정은\s*", body)
    if matched is None:
        return ""
    return _trim_particle(_cut_after(body, matched.end(), ("부터 적용",)))


def _also_event(body: str) -> str:
    """시행 당시 사건까지 적용하는 규칙의 조건구를 잘라 낸다."""
    matched = _ALSO_TIMING.search(body)
    if matched is None:
        return ""
    stops = (
        "에도 적용",
        "에도 이를 적용",
        "에 대해서도",
        "에 대하여도",
        "에 적용",
        "부터 적용",
        "에는",
        "에 대하여는",
    )
    event = _cut_after(body, matched.end(), stops, tail="적용한다")
    event = _trim_particle(event)
    return _drop_leading_mentions(event)


def _old_event(body: str) -> str:
    """시행 전 사실에 종전 규정을 따르는 규칙의 조건구를 잘라 낸다."""
    matched = _OLD_TIMING.search(body)
    if matched is None:
        return ""
    stops = (
        "에 대하여는",
        "에 대해서는",
        "에는",
        "에도",
        "에 따라",
        "에 따른",
        "에 의하",
        "은 ",
        "는 ",
        ",",
        ".",
        " 및 ",
        " 또는 ",
    )
    event = _cut_after(body, matched.start(), stops)
    event = _trim_particle(event)
    return _drop_leading_mentions(event)


def _subject_event(body: str) -> str:
    """'…한 자는' 같은 주어 부분을 조건구로 잘라 낸다."""
    cut = len(body)
    for matched in _TOPIC.finditer(body):
        following = body[matched.end() : matched.end() + 2]
        if following.startswith(_ADNOMINAL):
            continue
        cut = matched.start()
        break
    subject = body[:cut].strip(" ,")
    if cut == len(body):
        for word in ("것으로", "것으로서", "로 본다"):
            found = subject.find(word)
            if found > 0:
                subject = subject[:found].strip(" ,")
                break
    subject = _TIMING_HEAD.sub("", subject).strip(" ,")
    return _drop_leading_mentions(subject)


_R_START = "시행일을 정한 문장이라 날짜를 계산해 시행일로 넣었다."
_R_START_BAD = "시행한다는 말은 있지만 시행일을 읽지 못해 다른 규칙으로 두었다."
_R_NEW_FROM = "시행 뒤의 경우부터 새 규정을 적용하는 문장이라 적용례로 읽었다."
_R_GUESS_NEW = "시행 시점은 없지만 어느 경우부터 적용한다고 해 적용례로 짐작했다."
_R_GUESS_OLD = "시행 전의 경우에 개정규정을 적용하지 않는다고 해 경과조치로 짐작했다."
_R_OLD_BEFORE = "시행 전 사실에는 종전 규정을 따르게 하는 문장이라 경과조치로 읽었다."
_R_TREATED_AS = "시행 당시의 사실을 새 규정에 따른 것으로 보는 문장이라 의제 규칙으로 읽었다."
_R_GRACE = "시행일부터 정해진 기간을 주는 문장이라 유예 기간으로 읽었다."
_R_GRACE_NO_START = "시행일을 알 수 없어 유예 기간의 끝 날을 비웠다."
_R_GRACE_NO_SPAN = "기간 표현을 날짜로 바꾸지 못해 유예 기간의 끝 날을 비웠다."
_R_ALSO_BEFORE = "시행 당시 진행 중인 사건에도 적용하는 문장이라 적용례로 읽었다."
_R_EXPIRES = "효력이 끝나는 날을 정한 문장이라 유효기간으로 읽었다."
_R_EXPIRES_BAD = "효력이 끝나는 날을 읽지 못해 유효기간을 비웠다."
_R_OTHER_LAW = "다른 법령의 개정이나 관계를 다룬 규정이라 내용은 들여다보지 않았다."
_R_OTHER = "아는 규칙 모양에 맞지 않아 그 밖의 규칙으로 두었다."
_R_TARGETS_UNSURE = "대상 조문을 앞에서 물려받았거나 찾지 못해 확실하지 않다."
_R_UNRESOLVED = "가리키는 자리를 찾지 못해 확실하지 않은 규칙으로 두었다."
