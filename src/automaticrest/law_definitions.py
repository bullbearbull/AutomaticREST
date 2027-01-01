"""법령 행에서 정의된 용어와 그 뜻이 미치는 범위를 찾는다."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

_QUOTE = r"[“\"]([^”\"]{1,60})[”\"]"
#: “비고”란은처럼 서식의 칸을 가리키는 `란`은 정의가 아니다.
_TERM_IRAN = re.compile(_QUOTE + r"\s*(?:이란|란(?!으로|[은는을를에의이가]))")
_QUOTED = r"[“\"][^”\"]{1,60}[”\"]"
_NAMES = _QUOTED + r"(?:\s*(?:,|·|ㆍ|또는|혹은|이거나|이나|및|와|과)\s*" + _QUOTED + r")*"
_IRA = re.compile(
    r"이하\s*(?P<scope>[^()“\"]*?에서\s*)?(?:각각\s*)?"
    r"(?P<names>" + _NAMES + r")\s*(?:이라|라)\s*(?P<end>한다|하고|하며)"
)
#: `이라 하고` 뒤에 같은 괄호 안에서 이어 정하는 이름.
_IRA_NEXT = re.compile(
    r"[^()“\"]{0,60}?(?P<names>" + _NAMES + r")\s*(?:이라|라)\s*(?:한다|하고|하며)"
)
_GATA = re.compile(r"이하\s*(?P<scope>[^()]*?에서\s*)?같다")
_SCOPE_WORD = {
    "법": "law",
    "영": "law",
    "규칙": "law",
    "조례": "law",
    "편": "part",
    "장": "chapter",
    "절": "section",
    "관": "section",
    "조": "article",
    "항": "paragraph",
    "호": "item",
}
_SCOPE_RANK = {
    "law": 0,
    "part": 1,
    "chapter": 2,
    "section": 3,
    "article": 4,
    "paragraph": 5,
    "item": 6,
}
_HEADING = re.compile(r"제\s*(\d+)\s*(편|장|절|관)(?:의\s*(\d+))?")
_ARTICLE_REF = re.compile(r"제\s*(\d+)\s*조(?:의\s*(\d+))?")
_BORROWED = re.compile(
    r"「([^」]{1,60})」\s*(제\s*\d+\s*조(?:의\s*\d+)?"
    r"(?:제\s*\d+\s*항)?(?:제\s*\d+\s*호(?:의\s*\d+)?)?)?"
)
_LIST_INTRO = re.compile(r"(?:용어의\s*)?뜻은\s*다음과\s*같다|다음과\s*같이\s*정의한다")
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_NOT_TERM_AFTER = ("제목", "말", "표현", "단어", "문구", "이름으로", "책", "영화")
_TRAP_WORDS = ("다음 각 호", "다음 각 목", "각 호", "각 목")


@dataclass(frozen=True)
class Definition:
    """정의된 용어 하나와 그 뜻이 미치는 범위."""

    term: str
    place: str
    form: str
    text: str
    scope: str
    scope_place: str
    after: bool
    certain: bool
    reason: str
    phrase: str = ""
    borrowed: str = ""
    scope_from: str = ""
    scope_to: str = ""


@dataclass
class _Ctx:
    """행을 읽는 동안의 현재 자리."""

    part: str = ""
    chapter: str = ""
    section: str = ""
    part_key: str = ""
    chapter_key: str = ""
    section_key: str = ""
    headings: int = 0
    article: str = ""
    title: str = ""
    list_article: str = ""
    list_paragraph: str = ""
    places: tuple[str, ...] = ()


def _num(value: str) -> tuple[str, str]:
    """번호 칸을 본번호와 가지번호로 나눈다."""
    text = value.strip().rstrip(".")
    match = re.fullmatch(r"(\d+)(?:의(\d+))?", text)
    if match:
        return match.group(1), match.group(2) or ""
    if text and text[0] in _CIRCLED:
        return str(_CIRCLED.index(text[0]) + 1), ""
    return text, ""


def _place(row: Mapping[str, str], ctx: _Ctx) -> str:
    """행의 자리를 제3조제1항제2호가목 모양으로 만든다."""
    kind = row.get("구분", "")
    if kind == "제목":
        match = _HEADING.search(row.get("내용", ""))
        if match:
            branch = f"의{match.group(3)}" if match.group(3) else ""
            return f"제{match.group(1)}{match.group(2)}{branch}"
        return ""
    article, branch = _num(row.get("조문번호", ""))
    if not article.isdigit():
        return ctx.article
    place = f"제{article}조" + (f"의{branch}" if branch else "")
    branch_field = row.get("조문가지번호", "").strip()
    if branch_field.isdigit() and not branch:
        place += f"의{branch_field}"
    if kind in ("항", "호", "목"):
        para, para_branch = _num(row.get("항번호", ""))
        if para.isdigit():
            place += f"제{para}항"
            extra = row.get("항가지번호", "").strip()
            if para_branch or extra.isdigit():
                place += f"의{para_branch or extra}"
    if kind in ("호", "목"):
        item, item_branch = _num(row.get("호번호", ""))
        if item.isdigit():
            place += f"제{item}호"
            extra = row.get("호가지번호", "").strip()
            if item_branch or extra.isdigit():
                place += f"의{item_branch or extra}"
    if kind == "목":
        sub = row.get("목번호", "").strip().rstrip(".")
        if sub:
            place += f"{sub}목"
    return place


def _article_key(place: str) -> tuple[int, int]:
    """자리에서 조 번호를 꺼내 견줄 수 있는 값으로 만든다."""
    match = _ARTICLE_REF.search(place)
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2) or 0))


def _place_key(place: str) -> tuple[int, int, int, int, int, int]:
    """자리를 조·항·호 차례로 견줄 수 있는 값으로 만든다."""
    article = _article_key(place)
    para = re.search(r"제(\d+)항(?:의(\d+))?", place)
    item = re.search(r"제(\d+)호(?:의(\d+))?", place)
    return (
        article[0],
        article[1],
        int(para.group(1)) if para else 0,
        int(para.group(2) or 0) if para else 0,
        int(item.group(1)) if item else 0,
        int(item.group(2) or 0) if item else 0,
    )


def _sentence_at(text: str, index: int) -> str:
    """글에서 해당 위치가 든 문장을 돌려준다."""
    start = 0
    for match in re.finditer(r"[.。]\s+", text):
        if match.start() >= index:
            return text[start : match.start() + 1].strip()
        start = match.end()
    return text[start:].strip()


def _borrowed(text: str) -> str:
    """다른 법령에서 빌린 뜻이면 그 법령 이름과 자리를 돌려준다."""
    match = _BORROWED.search(text)
    if match and match.start() > 70 and "이란" not in text[: match.start()][-30:]:
        # 정의 문장 뒤쪽 제외 사유에 나온 다른 법령은 빌린 뜻이 아니다.
        head = text[: match.start()]
        if "말한다" in head or head.count(",") >= 2:
            return ""
    if not match:
        return ""
    tail = text[match.end() : match.end() + 12]
    if not match.group(2) and not re.match(
        r"\s*(?:에\s*따른|에\s*따라|에서\s*정한|의\s*규정에\s*따른|에\s*의한)", tail
    ):
        return ""
    place = re.sub(r"\s+", "", match.group(2) or "")
    return f"「{match.group(1)}」 {place}".strip()


def _scope_place(scope: str, ctx: _Ctx, place: str) -> str:
    """범위에 맞는 자리 이름을 돌려준다."""
    if scope == "law":
        return ""
    if scope == "part":
        return ctx.part
    if scope == "chapter":
        return ctx.chapter
    if scope == "section":
        return ctx.section
    if scope == "article":
        return _article_place(place)
    if scope == "paragraph":
        match = re.match(r"(제\d+조(?:의\d+)?제\d+항(?:의\d+)?)", place)
        return match.group(1) if match else place
    if scope == "item":
        # 항 없이 조 바로 아래에 호가 오는 조문도 있다.
        match = re.match(r"(제\d+조(?:의\d+)?(?:제\d+항(?:의\d+)?)?제\d+호(?:의\d+)?)", place)
        return match.group(1) if match else place
    return place


def _article_place(place: str) -> str:
    """자리에서 조 부분만 돌려준다."""
    match = re.match(r"(제\d+조(?:의\d+)?)", place)
    return match.group(1) if match else place


#: 범위에 적는 자리 하나. `이 항`, `같은 조`, `제5조의2`처럼 적고, 이어 적으면 한 자리다.
_REF_UNIT = (
    r"(?:(?:이|같은)\s*(?:법|영|규칙|조례|편|장|절|관|조|항|호)"
    r"|제\s*\d+\s*(?:조|항|호)(?:\s*의\s*\d+)?)"
)
_REF = re.compile(rf"{_REF_UNIT}(?:\s*{_REF_UNIT})*")
_REF_PART = re.compile(
    r"(?P<word>이|같은)\s*(?P<unit>법|영|규칙|조례|편|장|절|관|조|항|호)"
    r"|제\s*(?P<num>\d+)\s*(?P<level>조|항|호)(?:\s*의\s*(?P<branch>\d+))?"
)
_REF_LEVELS = ("조", "항", "호")
_REF_SCOPES = ("article", "paragraph", "item")
_SCOPE_REF_END = re.compile(
    r"(?:제\s*\d+\s*조(?:\s*의\s*\d+)?"
    r"(?:\s*제\s*\d+\s*항(?:\s*의\s*\d+)?)?"
    r"(?:\s*제\s*\d+\s*호(?:\s*의\s*\d+)?)?"
    r"|제\s*\d+\s*항(?:\s*의\s*\d+)?(?:\s*제\s*\d+\s*호(?:\s*의\s*\d+)?)?"
    r"|제\s*\d+\s*호(?:\s*의\s*\d+)?)"
    r"\s*에서\s*$"
)
#: 행의 글머리. `제3조(제목) ① 1. 가.`처럼 자리를 적은 부분이다.
_ROW_HEAD = re.compile(
    r"^(?:제\d+조(?:의\d+)?\s*\([^)]*\)\s*)?(?:[①-⑳]\s*)?"
    r"(?:\d+(?:의\d+)?\.\s*)?(?:[가-하]\.\s*)?"
)
#: 나란히 적은 자리 사이에 올 수 있는 말.
_REF_JOIN = re.compile(
    r"(?:각\s*[호목](?:\s*외의\s*부분)?|본문|단서|전단|후단"
    r"|부터|까지|내지|및|또는|와|과|,|·|ㆍ)\s*$"
)
_THIS_LAW = re.compile(r"이\s*(?:법|영|규칙|조례|조|항)\s*$")
_LAST_REF = re.compile(rf"{_REF_UNIT}\s*$")


def _place_parts(place: str) -> list[str]:
    """자리를 조·항·호 조각으로 나눈다. 없는 조각은 빈 글이다."""
    match = re.match(r"(제\d+조(?:의\d+)?)?(제\d+항(?:의\d+)?)?(제\d+호(?:의\d+)?)?", place)
    return [part or "" for part in match.groups()] if match else ["", "", ""]


def _resolve_ref(text: str, place: str, last: str = "") -> tuple[str, str | None] | None:
    """범위 참조 하나를 범위 이름과 자리로 바꾼다. `last`는 나란히 적은 바로 앞 자리다."""
    own, before = _place_parts(place), _place_parts(last or place)
    parts: list[str] | None = None
    whole = ""
    for match in _REF_PART.finditer(text):
        unit = match.group("unit") or match.group("level")
        if unit not in _REF_LEVELS:
            if match.group("word") == "이":
                whole = _SCOPE_WORD[unit]
            continue
        level = _REF_LEVELS.index(unit)
        if match.group("word"):
            parts = (own if match.group("word") == "이" else before)[: level + 1]
            continue
        if parts is None:
            # `제12항제3호 및 제4호`의 제4호는 앞 자리에, 홀로 적은 항·호는 이 조에 붙는다.
            parts = before if before[level] else own
        branch = f"의{match.group('branch')}" if match.group("branch") else ""
        parts = [*parts, "", ""][:level]
        parts.append(f"제{match.group('num')}{unit}{branch}")
    if parts is None:
        return (whole, None) if whole else None
    return _REF_SCOPES[len(parts) - 1], "".join(parts)


def _in_this_law(front: str) -> bool:
    """자리 앞의 글을 보고 그 자리가 이 법령의 것인지 본다.

    시행령의 `법 제5조제2항에서`는 법의 자리다. 분명히 이 법령인 것만 참이다.
    """
    rest = _ROW_HEAD.sub("", front).rstrip()
    while rest and _THIS_LAW.search(rest) is None:
        cut = _REF_JOIN.search(rest) or _LAST_REF.search(rest)
        if cut is None:
            return rest[-1] in ".。"
        rest = rest[: cut.start()].rstrip()
    return True


def _explicit_scope(before: str) -> str:
    """따옴표 앞의 이 법에서 같은 말에서 범위를 읽는다."""
    match = re.search(r"이\s*(법|영|규칙|조례|편|장|절|관|조|항|호)에서\s*$", before.strip())
    return _SCOPE_WORD[match.group(1)] if match else ""


_QUOTED_SPAN = re.compile('“[^”]*”|\u2018[^\u2019]*\u2019|"[^"]*"')
_SEPS = ",;\uff0c\uff1b"
_OPENERS = "([{\uff08"
_CLOSERS = ")]}\uff09"


def _last_sep_outside(text: str, seps: str) -> int:
    """닫힌 괄호와 따옴표 밖에서, 마지막 구절이 시작하기 바로 앞의 위치를 찾는다.

    닫히지 않은 괄호 안이면 그 안에서 찾는다. `구청장(자치구의 구청장을 말하며,`처럼 괄호 안의
    풀이가 쉼표로 끝나거나 괄호가 막 열렸으면, 줄여 부르는 것은 괄호 앞의 말이다.
    """
    masked = _QUOTED_SPAN.sub(lambda match: " " * len(match.group(0)), text).rstrip()
    end = len(masked)
    if masked.endswith(tuple(_SEPS + _OPENERS)):
        opened: list[int] = []
        for index, char in enumerate(masked):
            if char in _OPENERS:
                opened.append(index)
            elif char in _CLOSERS and opened:
                opened.pop()
        end = opened[-1] if opened else end
    depth = 0
    for index in range(end - 1, -1, -1):
        char = masked[index]
        if char in _CLOSERS:
            depth += 1
        elif char in _OPENERS:
            if not depth:
                return index
            depth -= 1
        elif not depth and char in seps:
            return index
    return -1


def _phrase_before(sentence: str, bracket_at: int) -> tuple[str, bool]:
    """괄호 앞 구절을 짐작하고 확실한지도 함께 돌려준다."""
    before = sentence[:bracket_at].strip()
    # 조 행의 글은 `제3조(제목)`으로 시작한다. 구절에서는 뺀다.
    before = re.sub(r"^제\d+조(?:의\d+)?\([^)]*\)\s*", "", before)
    before = re.sub(r"^\d+\.\s*", "", before)
    before = re.sub(r"^[①-⑳]\s*", "", before)
    # 마지막 쉼표 뒤가 대개 정의되는 구절이다.
    for seps in (";\uff1b", ",\uff0c"):
        at = _last_sep_outside(before, seps)
        if at >= 0:
            tail = before[at + 1 :].strip()
            if seps == ";\uff1b" or len(tail) >= 2:
                before = tail
    # 조사로 이어진 앞부분을 걷어 낸다.
    match = re.search(
        r"(?:은|는|을|를|에|에서|으로|로|와|과|및|또는|인|한|하는|된|있는)\s+"
        r"([^\s].*)$",
        before,
    )
    certain = True
    if len(before) > 50 and match and len(match.group(1)) >= 2:
        before = match.group(1).strip()
    if len(before) > 50 or re.search(r"(?:한다|된다|있다|없다|이다)\s*$", before):
        certain = False
    if not before:
        certain = False
    return before, certain


def find_definitions(rows: Iterable[Mapping[str, str]]) -> tuple[Definition, ...]:
    """법령 행에서 정의된 용어를 찾아 돌려준다."""
    ordered = sorted(
        enumerate(rows),
        key=lambda pair: (int(pair[1].get("순서") or 0) or pair[0] + 1, pair[0]),
    )
    row_list = [row for _, row in ordered]
    ranges = _heading_ranges(row_list)
    spots = [_place(row, _Ctx()) for row in row_list if row.get("구분") in _REF_LEVELS]
    ctx = _Ctx(places=tuple(dict.fromkeys(spots)))
    found: list[Definition] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    def add(defn: Definition) -> None:
        key = (defn.term, defn.place, defn.form, defn.scope, defn.scope_place)
        if key not in seen:
            seen.add(key)
            found.append(defn)

    for index, row in enumerate(row_list):
        kind = row.get("구분", "")
        text = (row.get("내용") or "").strip()
        if kind == "제목":
            match = _HEADING.search(text)
            if match:
                name = f"제{match.group(1)}{match.group(2)}"
                if match.group(3):
                    name += f"의{match.group(3)}"
                # 편마다 장 번호가, 장마다 절 번호가 되풀이될 수 있어 자리를 따로 센다.
                ctx.headings += 1
                key = f"{name}#{ctx.headings}"
                if match.group(2) == "편":
                    ctx.part, ctx.chapter, ctx.section = name, "", ""
                    ctx.part_key, ctx.chapter_key, ctx.section_key = key, "", ""
                elif match.group(2) == "장":
                    ctx.chapter, ctx.section = name, ""
                    ctx.chapter_key, ctx.section_key = key, ""
                else:
                    ctx.section = name
                    ctx.section_key = key
            continue
        # 제개정이유와 개정문은 조문이 아니라 설명 글이다.
        if kind in ("부칙", "제개정이유", "개정문") or not text:
            continue
        place = _place(row, ctx)
        if row.get("조문제목"):
            ctx.title = row["조문제목"]
        if kind == "조":
            ctx.article = _article_place(place)
            ctx.title = row.get("조문제목", "")
            if ctx.list_article and ctx.list_article != ctx.article:
                ctx.list_article = ""
                ctx.list_paragraph = ""
        if _LIST_INTRO.search(text):
            ctx.list_article = _article_place(place)
            ctx.list_paragraph = place if kind == "항" else ""
        in_list = bool(ctx.list_article) and _article_place(place) == ctx.list_article
        if in_list and ctx.list_paragraph and not place.startswith(ctx.list_paragraph):
            in_list = kind == "호" and _article_place(place) == ctx.list_article

        # 목록 항목은 아래 목까지 함께 정의 글로 삼는다.
        item_text = text
        if in_list and kind == "호":
            subs = []
            for later in row_list[index + 1 :]:
                if later.get("구분") != "목":
                    break
                subs.append((later.get("내용") or "").strip())
            if subs:
                item_text = "\n".join([text, *subs])

        for defn in _from_row(text, item_text, place, kind, ctx, in_list, ranges):
            add(defn)
    return tuple(found)


def _heading_ranges(
    row_list: list[Mapping[str, str]],
) -> dict[str, tuple[str, str]]:
    """편·장·절마다 그 안에 드는 조의 처음과 끝을 구한다."""
    headings: list[tuple[int, str, str]] = []
    articles: list[tuple[int, str]] = []
    ctx = _Ctx()
    count = 0
    for index, row in enumerate(row_list):
        kind = row.get("구분", "")
        if kind == "제목":
            match = _HEADING.search(row.get("내용", ""))
            if match:
                name = f"제{match.group(1)}{match.group(2)}"
                if match.group(3):
                    name += f"의{match.group(3)}"
                count += 1
                headings.append((index, f"{name}#{count}", match.group(2)))
        elif kind in _REF_LEVELS:
            article = _article_place(_place(row, ctx))
            if article:
                articles.append((index, article))
    level = {"편": 0, "장": 1, "절": 2, "관": 3}
    ranges: dict[str, tuple[str, str]] = {}
    for pos, (index, name, kind) in enumerate(headings):
        end = len(row_list)
        for later_index, _, later_kind in headings[pos + 1 :]:
            if level[later_kind] <= level[kind]:
                end = later_index
                break
        inside = [place for at, place in articles if index < at < end]
        if inside:
            ranges[name] = (inside[0], inside[-1])
    return ranges


def _make(
    term: str,
    place: str,
    form: str,
    text: str,
    scope: str,
    ctx: _Ctx,
    ranges: dict[str, tuple[str, str]],
    *,
    after: bool = False,
    certain: bool = True,
    reason: str = "정의하는 문장 모양이 분명하다.",
    phrase: str = "",
    scope_place: str | None = None,
) -> Definition:
    """범위 자리를 채워 정의 하나를 만든다."""
    resolved = _scope_place(scope, ctx, place) if scope_place is None else scope_place
    key = ""
    if scope_place is None:
        key = {"part": ctx.part_key, "chapter": ctx.chapter_key, "section": ctx.section_key}.get(
            scope, ""
        )
    scope_from, scope_to = ranges.get(key or resolved, ("", ""))
    return Definition(
        term=term.strip(),
        place=place,
        form=form,
        text=text.strip(),
        scope=scope,
        scope_place=resolved,
        after=after,
        certain=certain,
        reason=reason,
        phrase=phrase,
        borrowed=_borrowed(text),
        scope_from=scope_from,
        scope_to=scope_to,
    )


def _from_row(
    text: str,
    item_text: str,
    place: str,
    kind: str,
    ctx: _Ctx,
    in_list: bool,
    ranges: dict[str, tuple[str, str]],
) -> list[Definition]:
    """행 하나에서 정의를 모두 찾는다."""
    out: list[Definition] = []
    out.extend(_iran(text, item_text, place, kind, ctx, in_list, ranges))
    out.extend(_ira(text, place, ctx, ranges))
    return out


def _ref_before(text: str, place: str) -> tuple[str, str, bool]:
    """용어 바로 앞에 적힌 자리를 범위로 읽는다. 셋째 값은 다른 법령의 자리로 보인다는 뜻이다."""
    front = text.strip()
    ref = _SCOPE_REF_END.search(front)
    if ref is None:
        return "", "", False
    if not _in_this_law(front[: ref.start()]):
        return "", "", True
    found = _resolve_ref(ref.group(0), place)
    return (found[0], found[1] or "", False) if found else ("", "", False)


def _iran(
    text: str,
    item_text: str,
    place: str,
    kind: str,
    ctx: _Ctx,
    in_list: bool,
    ranges: dict[str, tuple[str, str]],
) -> list[Definition]:
    """이란·란으로 정의하는 용어를 찾는다."""
    out: list[Definition] = []
    for match in _TERM_IRAN.finditer(text):
        term = match.group(1).strip()
        if not term or term in _TRAP_WORDS or "「" in term:
            continue
        after_text = text[match.end() :].lstrip()
        if after_text.startswith(_NOT_TERM_AFTER):
            continue
        sentence = _sentence_at(text, match.start())
        before = text[: match.start()]
        scope = _explicit_scope(before[-30:])
        ref_place = ""
        elsewhere = False
        if not scope:
            scope, ref_place, elsewhere = _ref_before(before, place)
        # “甲” 또는 “乙”이란처럼 앞 이름도 같은 정의를 받는다.
        terms = [term]
        head = before.rstrip()
        while True:
            head = re.sub(r"(?:또는|혹은|이거나|이나|및|와|과|,|·|ㆍ)\s*$", "", head).rstrip()
            joined = re.search(_QUOTE + r"\s*$", head)
            if not joined:
                break
            terms.insert(0, joined.group(1).strip())
            head = head[: joined.start()].rstrip()
            if not re.search(r"(?:또는|혹은|이거나|이나|및|와|과|,|·|ㆍ)\s*$", head):
                break
        if not scope and not ref_place:
            scope = _explicit_scope(head[-30:])
            if not scope:
                scope, ref_place, elsewhere = _ref_before(head, place)
        at_start = bool(re.match(r"\s*(?:\d+\.\s*|[①-⑳]\s*)?[“\"]", sentence))
        says = bool(re.search(r"(?:말한다|의미한다|뜻한다|말하며|의미하며)", sentence))
        in_def_article = "정의" in ctx.title
        if not (scope or in_list or in_def_article or (at_start and says) or says):
            continue
        if not says and not (in_list or in_def_article):
            continue
        certain = True
        reason = "정의하는 문장 모양이 분명하다."
        if not scope:
            if in_list or in_def_article:
                scope = "law"
            else:
                scope = "article"
                certain = False
                reason = "범위가 적혀 있지 않아 이 조로 짐작했다."
            if elsewhere:
                certain = False
                reason = "다른 법령의 자리에서 쓰는 말일 수 있어 범위를 짐작했다."
        shown = item_text if in_list and kind == "호" else sentence
        for name in terms:
            if name in _TRAP_WORDS:
                continue
            out.append(
                _make(
                    name,
                    place,
                    "이란",
                    shown,
                    scope,
                    ctx,
                    ranges,
                    certain=certain,
                    reason=reason,
                    scope_place=ref_place or None,
                )
            )
    return out


def _ira(
    text: str,
    place: str,
    ctx: _Ctx,
    ranges: dict[str, tuple[str, str]],
) -> list[Definition]:
    """이하 …이라 한다로 줄여 부르는 용어를 찾는다."""
    out: list[Definition] = []
    covered: list[tuple[int, int]] = []
    for match in _IRA.finditer(text):
        sentence = _sentence_at(text, match.start())
        cut = _match_start_in_sentence(text, sentence, match.start())
        if cut > 0 and sentence[cut - 1] == "(":
            cut -= 1
        phrase, phrase_certain = _phrase_before(sentence, cut)
        names = re.findall(_QUOTE, match.group("names"))
        last = match
        while last.group(0).endswith(("하고", "하며")):
            following = _IRA_NEXT.match(text, last.end())
            if not following:
                break
            names += re.findall(_QUOTE, following.group("names"))
            last = following
        covered.append((match.start(), last.end()))
        # 이름이 여럿이면 같은 구절의 다른 이름인지, 하나씩 다른 것인지 알 수 없다.
        several = len(names) > 1
        for scope, scope_place, certain, reason in _ira_scopes(
            match.group("scope") or "", place, ctx
        ):
            if not phrase_certain:
                reason = "괄호 앞 구절이 어디서 시작하는지 분명하지 않다."
            elif several:
                reason = "이름이 여럿이라 각각이 가리키는 구절을 나누지 못했다."
            for raw in names:
                term = raw.strip()
                if not term or term in _TRAP_WORDS:
                    continue
                out.append(
                    _make(
                        term,
                        place,
                        "이라 한다",
                        sentence,
                        scope,
                        ctx,
                        ranges,
                        after=True,
                        certain=certain and phrase_certain and not several,
                        reason=reason,
                        phrase=phrase,
                        scope_place=scope_place,
                    )
                )
    # (이하 이 항에서 같다): 괄호 바로 앞이 따옴표 용어일 때만 그 용어를 다시 쓴다.
    for match in _GATA.finditer(text):
        if any(start <= match.start() < end for start, end in covered):
            continue
        term = _term_before_bracket(text, match.start())
        if not term or term in _TRAP_WORDS:
            continue
        sentence = _sentence_at(text, match.start())
        scopes = _ira_scopes(match.group(1) or "", place, ctx)
        for scope, scope_place, certain, reason in scopes:
            out.append(
                _make(
                    term,
                    place,
                    "이라 한다",
                    sentence,
                    scope,
                    ctx,
                    ranges,
                    after=True,
                    certain=certain,
                    reason=reason,
                    phrase=term,
                    scope_place=scope_place,
                )
            )
    return out


def _term_before_bracket(text: str, index: int) -> str:
    """`index`를 감싼 괄호 바로 앞에 선, 같은 행의 따옴표 용어를 돌려준다."""
    depth = 0
    for at in range(index - 1, -1, -1):
        if text[at] == ")":
            depth += 1
        elif text[at] == "(":
            if depth:
                depth -= 1
                continue
            head = text[:at].rstrip()
            found = [
                name.strip()
                for name in re.findall(_QUOTE, head)
                if head.rstrip('”"').endswith(name.strip())
            ]
            return max(found, key=len, default="")
    return ""


def _match_start_in_sentence(text: str, sentence: str, index: int) -> int:
    """행 글에서의 위치를 문장 안 위치로 바꾼다."""
    start = text.rfind(sentence[:20], 0, index + 1) if sentence else 0
    if start < 0:
        # 문장이 행 중간에서 시작하면 앞 문장 끝을 찾는다.
        cut = text.rfind(". ", 0, index)
        start = cut + 2 if cut >= 0 else 0
    return max(0, index - start)


def _between(first: str, last: str, ctx: _Ctx) -> list[str]:
    """`제3조부터 제6조까지`의 사이에 있는 자리를 이 법령의 행에서 찾는다."""
    low, high = _place_parts(first), _place_parts(last)
    level = max(index for index, part in enumerate(high) if part)
    if low[:level] != high[:level] or not low[level] or any(low[level + 1 :]):
        return []
    return [
        spot
        for spot in ctx.places
        if _place_key(first) < _place_key(spot) < _place_key(last)
        and _place_parts(spot)[:level] == high[:level]
        and not any(_place_parts(spot)[level + 1 :])
    ]


def _ira_scopes(scope_text: str, place: str, ctx: _Ctx) -> list[tuple[str, str | None, bool, str]]:
    """이하 뒤의 범위 말을 범위 목록으로 바꾼다."""
    cleaned = scope_text.strip()
    if not cleaned:
        return [("law", "", True, "이하로 줄여 부르는 모양이 분명하다.")]
    results: list[tuple[str, str | None, bool, str]] = []
    seen: set[tuple[str, str | None]] = set()
    last, end = "", 0
    for match in _REF.finditer(cleaned):
        gap, end = cleaned[end : match.start()], match.end()
        found = _resolve_ref(match.group(0), place, last)
        # `별표 제3호`는 조문의 자리가 아니다.
        if found is None or re.search(r"(?:별표|서식)\s*(?:\d+(?:의\d+)?)?\s*$", gap):
            continue
        spots = [found]
        if found[1] and last and re.fullmatch(r"\s*(?:부터|내지|~)\s*", gap):
            spots = [*((found[0], spot) for spot in _between(last, found[1], ctx)), found]
        for spot in spots:
            if spot not in seen:
                seen.add(spot)
                reason = "적힌 범위에서 줄여 부르는 모양이 분명하다."
                results.append((spot[0], spot[1], True, reason))
        last = found[1] or last
    if results:
        return results
    return [("law", "", False, "범위 말을 읽지 못해 법 전체로 짐작했다.")]


def meaning_at(definitions: Iterable[Definition], term: str, place: str) -> Definition | None:
    """자리에서 적용되는 용어의 정의를 가장 좁은 범위부터 찾는다."""
    candidates = []
    for defn in definitions:
        if defn.term != term:
            continue
        if defn.after and _place_key(place) < _place_key(defn.place):
            # 같은 조 안에서도 정의보다 앞 항·호에는 미치지 않는다.
            if _article_key(place) == _article_key(defn.place):
                continue
            if _article_key(place) < _article_key(defn.place):
                continue
        if _contains(defn, place):
            candidates.append(defn)
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda defn: (_SCOPE_RANK.get(defn.scope, 0), _place_key(defn.place)),
    )


def _contains(defn: Definition, place: str) -> bool:
    """정의의 범위가 자리를 품는지 본다."""
    if defn.scope == "law":
        return True
    if defn.scope in ("part", "chapter", "section"):
        if defn.scope_from and defn.scope_to:
            key = _article_key(place)
            return _article_key(defn.scope_from) <= key <= _article_key(defn.scope_to)
        return False
    if defn.scope == "article":
        return _article_place(place) == defn.scope_place
    if not place.startswith(defn.scope_place):
        return False
    # 아래 호(`제…`)와 목(`가목`)은 품고, `제1항의2` 같은 가지 자리는 품지 않는다.
    rest = place[len(defn.scope_place) :]
    return not rest or rest.startswith("제") or (rest.endswith("목") and rest[0] != "의")
