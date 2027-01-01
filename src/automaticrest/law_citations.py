"""법령 행의 글에서 다른 조문을 가리키는 인용을 찾아 연결한다."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TypeVar

_T = TypeVar("_T", bound=tuple[str, ...])
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_SKIP_KINDS = ("제목", "부칙", "제개정이유", "개정문")
_SCAN_KINDS = ("조", "항", "호", "목")
#: 개정 표시. 조문 인용이 아니므로 지우고 읽는다.
_MARK = re.compile(r"<[^<>]{0,80}>|\[[^\[\]]{0,40}(?:개정|신설|삭제|이동)[^\[\]]{0,40}\]")
#: 목에 붙는 글자. 하 다음은 거·너·더로 이어진다.
_LETTERS = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"
#: 조·항·호·목이 이어진 자리 하나. 앞부분이 비면 뒤 항목만 적은 것이다.
_CHAIN = (
    r"(?:제\s*(?P<article>\d+)\s*조(?:\s*의\s*(?P<article_branch>\d+))?)?"
    r"\s*(?:제\s*(?P<paragraph>\d+)\s*항(?:\s*의\s*(?P<paragraph_branch>\d+))?)?"
    r"\s*(?:제\s*(?P<item>\d+)\s*호(?:\s*의\s*(?P<item_branch>\d+))?)?"
    rf"\s*(?P<subitem>[{_LETTERS}]\s*목(?:\s*의\s*\d+)?)?"
)
_CHAIN_RE = re.compile(_CHAIN)
#: 인용이 시작될 수 있는 자리들. 법령 이름, 상대말, 숫자 자리 차례로 본다.
_START = re.compile(
    r"「(?P<bracket>[^」]{1,80})」"
    r"|(?<![가-힣])(?P<relative_law>같은\s*법(?:령|률)?|동법|이\s*법(?:률)?|같은\s*영|이\s*영|이\s*규칙)"
    r"(?P<relative_suffix>\s*시행령|\s*시행규칙)?"
    r"|(?<![가-힣A-Za-z0-9])(?P<bare_law>법|영)(?=\s+제\s*\d+\s*조)"
    r"|(?<![가-힣])(?P<relative_place>"
    r"(?:같은\s*|동|이\s*)조(?![문치건직합사정례회])|전조(?![문치건직합사정례회등명])"
    r"|(?:같은\s*|동|전|이\s*)항(?![목공만해])|(?:같은\s*|동|전|이\s*)호(?![회인텔수])"
    r")"
    r"|제\s*\d+\s*(?:조|항|호)"
    rf"|(?<![가-힣])[{_LETTERS}]\s*목(?![차적재장표록])"
)
_RANGE_GAP = re.compile(r"\s*(?:부터|내지|~)\s*")
_RANGE_END = re.compile(r"\s*까지")
_LIST_GAP = re.compile(r"\s*(?:,|·|ㆍ|및|와|과|또는|이나|혹은)\s*(?:및\s*)?")
_LAW_LIKE = re.compile(r"(?:법|법률|령|규칙|조례|헌법|조약|협정|규정)$")
_HEADING_HEAD = re.compile(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*(?:\([^()]*\))?\s*")
_ROW_HEAD = re.compile(rf"^\s*(?:[①-⑳]|\d+\s*\.|[{_LETTERS}](?:의\d+)?\s*\.)\s*")
#: 「」 없이 적은 다른 법령·문서의 이름으로 끝나는 글. 이 법 조문으로 연결하지 않는다.
_BARE_NAME = re.compile(
    r"(?:법|법률|령|규칙|조례|규정|협정|조약|협약|정관|약관|지침|고시|예규|훈령)$"
)
_NOT_A_NAME = re.compile(r"(?:방법|위법|적법|불법|합법|편법|수법|해법|명령)$")
#: 뒤의 번호가 조문이 아니라 별표·서식의 번호인 글.
_ATTACHMENT = re.compile(r"(?:별지|별표|서식)\s*(?:\d+(?:\s*의\s*\d+)?)?$")
#: 뒤의 번호가 조문이 아니라 법령·문서의 번호인 글.
_DOCUMENT_NUMBER = re.compile(r"(?:법률|령|부령|조례|규칙|고시|훈령|예규|공고)$")
_ANNEX = re.compile(r"부칙(?:의)?$")


@dataclass(frozen=True)
class Citation:
    """인용 하나와 그것이 가리키는 자리.

    ``law``가 비면 이 법령이다. ``article`` 등은 ``제3조의2`` 모양으로
    적고, 범위이면 ``*_last``에 끝 자리를 적는다. 범위가 아니면
    ``*_last``는 비어 있다. ``exists``는 이 법령 안을 가리킬 때만
    행에 그 자리가 있는지이며, 아니면 ``None``이다.
    """

    place: str
    words: str
    law: str
    article: str
    paragraph: str
    item: str
    subitem: str
    certain: bool
    reason: str
    exists: bool | None
    article_last: str = ""
    paragraph_last: str = ""
    item_last: str = ""
    subitem_last: str = ""

    @property
    def target(self) -> str:
        """가리키는 자리를 한 줄로 적는다. 범위이면 처음과 끝을 잇는다."""
        first = self.article + self.paragraph + self.item + self.subitem
        last = self.article_last + self.paragraph_last + self.item_last + self.subitem_last
        if not last:
            return first
        return f"{first}부터 {last}까지"


@dataclass
class _Spot:
    """가리키는 자리 하나를 단계별로 나눈 것."""

    law: str = ""
    article: str = ""
    paragraph: str = ""
    item: str = ""
    subitem: str = ""
    certain: bool = True
    reason: str = ""

    def copy(self) -> _Spot:
        """같은 값의 새 자리를 돌려준다."""
        return _Spot(
            self.law,
            self.article,
            self.paragraph,
            self.item,
            self.subitem,
            self.certain,
            self.reason,
        )


def find_citations(rows: Iterable[Mapping[str, str]], law_name: str) -> tuple[Citation, ...]:
    """법령 하나의 행에서 인용을 모두 찾아 돌려준다.

    상대말(``같은 법``, ``전항`` 등)은 같은 글에서 앞에 나온 인용으로만
    푼다. 앞에 없거나 둘 이상이 맞으면 확실하지 않다고 적는다.
    제목·부칙 행과 개정 표시는 인용으로 보지 않는다.
    """
    ordered = sorted(
        enumerate(rows),
        key=lambda pair: (int(pair[1].get("순서") or 0) or pair[0] + 1, pair[0]),
    )
    row_list = [row for _, row in ordered]
    places = _known_places(row_list)
    current_name = " ".join((law_name or "").split())
    found: list[Citation] = []
    for row in row_list:
        kind = row.get("구분", "")
        if kind in _SKIP_KINDS or kind not in _SCAN_KINDS:
            continue
        text = (row.get("내용") or "").strip()
        if not text:
            continue
        place = _place(row)
        found.extend(_scan(text, kind, place, current_name, places))
    return tuple(found)


def _known_places(rows: list[Mapping[str, str]]) -> set[str]:
    """행에 있는 자리와 그 윗자리를 모두 모은다."""
    known: set[str] = set()
    for row in rows:
        if row.get("구분", "") not in _SCAN_KINDS:
            continue
        spot = _spot_of_place(_place(row))
        for cut in (
            spot.article,
            spot.article + spot.paragraph,
            spot.article + spot.paragraph + spot.item,
            spot.article + spot.paragraph + spot.item + spot.subitem,
        ):
            if cut:
                known.add(cut)
    return known


def _num(value: str) -> tuple[str, str]:
    """번호 칸을 본번호와 가지번호로 나눈다."""
    text = value.strip().rstrip(".")
    match = re.fullmatch(r"(\d+)(?:의(\d+))?", text)
    if match:
        return match.group(1), match.group(2) or ""
    if text and text[0] in _CIRCLED:
        return str(_CIRCLED.index(text[0]) + 1), ""
    return text, ""


def _place(row: Mapping[str, str]) -> str:
    """행의 자리를 제3조제1항제2호가목 모양으로 만든다."""
    kind = row.get("구분", "")
    article, branch = _num(row.get("조문번호", ""))
    if not article.isdigit():
        return ""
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
        letter, _, branch_text = sub.partition("의")
        if letter:
            place += f"{letter}목"
            extra = branch_text or row.get("목가지번호", "").strip()
            if extra.isdigit():
                place += f"의{extra}"
    return place


def _spot_of_place(place: str) -> _Spot:
    """자리 글자를 단계별로 나눈다."""
    match = _CHAIN_RE.fullmatch(place)
    if match is None:
        return _Spot()
    return _spot_of_chain(match)


def _spot_of_chain(match: re.Match[str]) -> _Spot:
    """자리 묶음 하나를 단계별 자리로 바꾼다."""
    spot = _Spot()
    if match.group("article"):
        spot.article = f"제{match.group('article')}조"
        if match.group("article_branch"):
            spot.article += f"의{match.group('article_branch')}"
    if match.group("paragraph"):
        spot.paragraph = f"제{match.group('paragraph')}항"
        if match.group("paragraph_branch"):
            spot.paragraph += f"의{match.group('paragraph_branch')}"
    if match.group("item"):
        spot.item = f"제{match.group('item')}호"
        if match.group("item_branch"):
            spot.item += f"의{match.group('item_branch')}"
    if match.group("subitem"):
        spot.subitem = re.sub(r"\s+", "", match.group("subitem"))
    return spot


def _chain_at(text: str, at: int) -> tuple[_Spot, int] | None:
    """해당 위치에서 조·항·호·목 묶음을 읽는다. 없으면 ``None``."""
    match = _CHAIN_RE.match(text, at)
    if match is None or match.end() == at:
        return None
    spot = _spot_of_chain(match)
    if not (spot.article or spot.paragraph or spot.item or spot.subitem):
        return None
    # 제3조문처럼 다른 낱말의 일부이면 인용이 아니다.
    tail = text[match.end() : match.end() + 1]
    if spot.article and not spot.paragraph and tail == "문":
        return None
    return spot, match.end()


def _parent_name(law_name: str, suffix: str) -> str:
    """시행령·시행규칙 이름에서 모법 이름을 꺼낸다."""
    if law_name.endswith(suffix):
        return law_name[: -len(suffix)].strip()
    return ""


def _normalize_law(name: str, law_name: str) -> str:
    """이 법령 자신을 가리키면 빈 값으로 바꾼다."""
    cleaned = " ".join(name.split())
    return "" if cleaned == law_name else cleaned


class _Scanner:
    """글 하나를 읽으며 앞 인용을 기억한다."""

    def __init__(self, place: str, law_name: str, known: set[str]) -> None:
        self.place = place
        self.law_name = law_name
        self.known = known
        self.own = _spot_of_place(place)
        #: 앞에 나온 인용들의 후보. 상대말은 이 안에서만 푼다.
        self.laws: set[str] = set()
        self.articles: set[tuple[str, str]] = set()
        self.paragraphs: set[tuple[str, str, str]] = set()
        self.items: set[tuple[str, str, str, str]] = set()
        self.saw_citation = False
        self.last: _Spot | None = None
        self.last_end = -1

    def scan(self, text: str) -> list[Citation]:
        """글에서 인용을 차례로 찾는다."""
        cleaned = _MARK.sub(lambda m: " " * len(m.group()), text)
        found: list[Citation] = []
        pos = 0
        while pos < len(cleaned):
            match = _START.search(cleaned, pos)
            if match is None:
                break
            parsed = self._parse(cleaned, match)
            if parsed is None:
                pos = match.end()
                continue
            spot, end, mention = parsed
            if mention:
                # 조문 없이 법령 이름만 나온 것은 후보로만 기억한다.
                if spot.certain:
                    self.laws.add(spot.law)
                pos = end
                continue
            spot, end, last = self._maybe_range(cleaned, spot, end)
            words = " ".join(text[match.start() : end].split())
            found.append(self._citation(words, spot, last))
            self._remember(spot, last)
            self.last = last if last is not None else spot
            self.last_end = end
            pos = end
        return found

    def _citation(self, words: str, spot: _Spot, last: _Spot | None) -> Citation:
        """자리 하나를 인용 기록으로 바꾼다."""
        exists: bool | None = None
        if spot.certain and not spot.law and spot.article:
            first = spot.article + spot.paragraph + spot.item + spot.subitem
            exists = first in self.known
            if exists and last is not None:
                tail = last.article + last.paragraph + last.item + last.subitem
                exists = tail in self.known
        return Citation(
            place=self.place,
            words=words,
            law=spot.law,
            article=spot.article,
            paragraph=spot.paragraph,
            item=spot.item,
            subitem=spot.subitem,
            certain=spot.certain,
            reason=spot.reason,
            exists=exists,
            article_last=last.article if last else "",
            paragraph_last=last.paragraph if last else "",
            item_last=last.item if last else "",
            subitem_last=last.subitem if last else "",
        )

    def _remember(self, spot: _Spot, last: _Spot | None) -> None:
        """확실한 인용을 상대말 후보에 넣는다."""
        self.saw_citation = True
        if not spot.certain:
            return
        for one in (spot, last):
            if one is None:
                continue
            self.laws.add(one.law)
            if one.article:
                self.articles.add((one.law, one.article))
            if one.article and one.paragraph:
                self.paragraphs.add((one.law, one.article, one.paragraph))
            if one.article and one.paragraph and one.item:
                self.items.add((one.law, one.article, one.paragraph, one.item))

    def _parse(self, text: str, match: re.Match[str]) -> tuple[_Spot, int, bool] | None:
        """인용 시작 하나를 자리로 푼다. 셋째 값은 이름만 나온 경우다."""
        if match.group("bracket") is not None:
            return self._parse_bracket(text, match)
        if match.group("relative_law") is not None:
            return self._parse_relative_law(text, match)
        if match.group("bare_law") is not None:
            return self._parse_bare_law(text, match)
        if match.group("relative_place") is not None:
            return self._parse_relative_place(text, match)
        chain = _chain_at(text, match.start())
        if chain is None:
            return None
        spot, end = chain
        before = text[: match.start()].rstrip()
        if _ATTACHMENT.search(before):
            return None
        if not spot.article and spot.item and _DOCUMENT_NUMBER.search(before):
            return None
        if _ANNEX.search(before):
            spot.certain = False
            spot.reason = "부칙의 조문이라 이 법 조문으로 연결하지 않음"
            return spot, end, False
        if spot.article and _BARE_NAME.search(before) and not _NOT_A_NAME.search(before):
            spot.certain = False
            spot.reason = "법령 이름에 「」가 없어 어느 법령인지 알 수 없음"
            return spot, end, False
        self._fill_missing(text, match.start(), spot)
        return spot, end, False

    def _parse_bracket(self, text: str, match: re.Match[str]) -> tuple[_Spot, int, bool] | None:
        """「법령 이름」 뒤의 조문을 읽는다."""
        name = " ".join(match.group("bracket").split())
        at = match.end()
        suffix = re.match(r"\s*(시행령|시행규칙)", text[at:])
        if suffix:
            name = f"{name} {suffix.group(1)}"
            at += suffix.end()
        # 「…」(이하 "…법"이라 한다) 뒤의 조문도 그 법령의 것이다.
        aside = re.match(r"\s*\([^()]*\)", text[at:])
        if aside:
            at += aside.end()
        chain = _chain_at(text, _skip_space(text, at))
        if chain is None or not chain[0].article:
            if _LAW_LIKE.search(name):
                spot = _Spot(law=_normalize_law(name, self.law_name))
                return spot, match.end(), True
            return None
        spot, end = chain
        spot.law = _normalize_law(name, self.law_name)
        return spot, end, False

    def _parse_relative_law(
        self, text: str, match: re.Match[str]
    ) -> tuple[_Spot, int, bool] | None:
        """같은 법·이 법 같은 말 뒤의 조문을 읽는다."""
        # 붙여 쓴 말(같은법·이법)도 띄어 쓴 말과 같다. 법령·법률은 법으로 본다.
        word = re.sub(r"\s+", "", match.group("relative_law"))
        word = re.sub(r"법[령률]$", "법", word)
        suffix = (match.group("relative_suffix") or "").strip()
        chain = _chain_at(text, _skip_space(text, match.end()))
        if chain is None or not chain[0].article:
            if word == "이법" and not suffix:
                return _Spot(law=""), match.end(), True
            return None
        spot, end = chain
        base, certain, reason = self._law_base(word)
        spot.certain, spot.reason = certain, reason
        if certain:
            name = f"{base} {suffix}".strip() if suffix else base
            spot.law = _normalize_law(name, self.law_name)
        return spot, end, False

    def _law_base(self, word: str) -> tuple[str, bool, str]:
        """상대말이 가리키는 법령 이름을 구한다."""
        if word in ("이법", "이영", "이규칙"):
            return self.law_name, True, ""
        if word in ("같은법", "동법", "같은영"):
            if not self.laws:
                return "", False, "같은 글 앞에 인용이 없어 어느 법령인지 알 수 없음"
            if len(self.laws) > 1:
                return "", False, "앞 인용이 둘 이상이라 어느 법령인지 알 수 없음"
            only = next(iter(self.laws))
            return (only or self.law_name), True, ""
        return "", False, "어느 법령인지 알 수 없음"

    def _parse_bare_law(self, text: str, match: re.Match[str]) -> tuple[_Spot, int, bool] | None:
        """시행령·시행규칙에서 법·영이 모법을 가리키는 경우를 읽는다."""
        word = match.group("bare_law")
        chain = _chain_at(text, _skip_space(text, match.end()))
        if chain is None or not chain[0].article:
            return None
        spot, end = chain
        parent = _parent_name(self.law_name, "시행규칙") or _parent_name(self.law_name, "시행령")
        if word == "법" and parent:
            spot.law = _normalize_law(parent, self.law_name)
        elif word == "영" and self.law_name.endswith("시행규칙") and parent:
            spot.law = _normalize_law(f"{parent} 시행령", self.law_name)
        elif word == "영" and self.law_name.endswith("시행령"):
            # 시행령 안에서 영은 이 영 자신을 줄여 부른 것으로 본다.
            spot.law = ""
        else:
            spot.certain = False
            spot.reason = "모법이 어느 법령인지 알 수 없음"
        return spot, end, False

    def _parse_relative_place(
        self, text: str, match: re.Match[str]
    ) -> tuple[_Spot, int, bool] | None:
        """같은 조·전항 같은 말과 뒤에 이어지는 자리를 읽는다."""
        word = re.sub(r"\s+", "", match.group("relative_place"))
        unit = word[-1]
        spot = _Spot()
        if word.startswith("이"):
            spot.law = ""
            spot.article = self.own.article
            if unit in ("항", "호"):
                spot.paragraph = self.own.paragraph
            if unit == "호":
                spot.item = self.own.item
            if (
                not spot.article
                or (unit != "조" and not spot.paragraph)
                or (unit == "호" and not spot.item)
            ):
                spot.certain = False
                spot.reason = "적힌 자리의 조·항·호를 알 수 없음"
        elif word.startswith("전"):
            # 전조·전항·전호는 앞 인용이 아니라 적힌 자리의 바로 앞이다.
            self._previous(spot, unit)
        elif unit == "조":
            picked = self._pick(self.articles, "조")
            if picked is None:
                spot.certain = False
                spot.reason = self._pick_reason(self.articles, "조")
            else:
                spot.law, spot.article = picked
        elif unit == "항":
            picked_para = self._pick(self.paragraphs, "항")
            if picked_para is None:
                spot.certain = False
                spot.reason = self._pick_reason(self.paragraphs, "항")
            else:
                spot.law, spot.article, spot.paragraph = picked_para
        else:
            picked_item = self._pick(self.items, "호")
            if picked_item is None:
                spot.certain = False
                spot.reason = self._pick_reason(self.items, "호")
            else:
                spot.law, spot.article, spot.paragraph, spot.item = picked_item
        end = match.end()
        chain = _chain_at(text, _skip_space(text, end))
        if chain is not None:
            extra, chain_end = chain
            # 같은 조 제2항처럼 뒤 자리가 앞 자리를 채우거나 바꾼다.
            if extra.article:
                return spot, end, False
            for field in ("article", "paragraph", "item", "subitem"):
                value = getattr(extra, field)
                if value:
                    setattr(spot, field, value)
            end = chain_end
        return spot, end, False

    def _pick(self, options: set[_T], unit: str) -> _T | None:
        """후보가 하나일 때만 그 후보를 돌려준다."""
        del unit
        if len(options) == 1:
            return next(iter(options))
        return None

    def _pick_reason(self, options: set[_T], unit: str) -> str:
        """후보를 고를 수 없는 까닭을 적는다."""
        if not options:
            if self.saw_citation:
                return f"앞 인용에 {unit}가 없어 알 수 없음"
            return "같은 글 앞에 인용이 없어 알 수 없음"
        return f"앞 인용이 둘 이상이라 어느 {unit}인지 알 수 없음"

    def _previous(self, spot: _Spot, unit: str) -> None:
        """적힌 자리 바로 앞의 조·항·호를 채운다. 알 수 없으면 확실하지 않다고 적는다."""
        spot.article = self.own.article
        if unit in ("항", "호"):
            spot.paragraph = self.own.paragraph
        if unit == "호":
            spot.item = self.own.item
        field = {"조": "article", "항": "paragraph", "호": "item"}[unit]
        value = getattr(spot, field)
        match = re.fullmatch(rf"제(\d+){unit}(?:의\d+)?", value)
        if match is None:
            spot.certain = False
            spot.reason = f"적힌 자리의 {unit}를 알 수 없음"
            return
        number = int(match.group(1))
        previous = f"제{number - 1}{unit}"
        head = {"조": "", "항": spot.article, "호": spot.article + spot.paragraph}[unit]
        # 가지번호가 끼면 바로 앞이 어느 것인지 글자만으로는 고를 수 없다.
        branched = "의" in value or any(one.startswith(f"{head}{previous}의") for one in self.known)
        if branched:
            spot.certain = False
            spot.reason = f"가지번호가 있어 앞 {unit}를 알 수 없음"
        elif number <= 1:
            spot.certain = False
            spot.reason = f"앞 {unit}가 없음"
        else:
            setattr(spot, field, previous)

    def _fill_missing(self, text: str, start: int, spot: _Spot) -> None:
        """숫자 자리에서 빠진 윗자리를 목록 앞 인용이나 적힌 자리로 채운다."""
        listed = (
            self.last is not None
            and self.last_end >= 0
            and _LIST_GAP.fullmatch(text[self.last_end : start]) is not None
        )
        before = self.last if listed else None
        # 확실하지 않은 인용에 이어 적은 것도 확실하지 않다.
        if before is not None and not before.certain:
            spot.certain, spot.reason = False, before.reason
        if spot.article:
            if before is not None:
                spot.law = before.law
            return
        # 제2항·제2호·가목만 적으면 목록 앞 인용, 아니면 적힌 자리를 따른다.
        source = before if before is not None else self.own
        spot.law = before.law if before is not None else ""
        spot.article = source.article
        if not spot.paragraph:
            spot.paragraph = source.paragraph
        if not spot.item and spot.subitem:
            spot.item = source.item
        if not spot.article:
            spot.certain = False
            spot.reason = "어느 조의 자리인지 알 수 없음"
        elif spot.item and not spot.paragraph:
            spot.certain = False
            spot.reason = "어느 항의 호인지 알 수 없음"
        elif spot.subitem and not spot.item:
            spot.certain = False
            spot.reason = "어느 호의 목인지 알 수 없음"

    def _maybe_range(self, text: str, spot: _Spot, end: int) -> tuple[_Spot, int, _Spot | None]:
        """부터·까지나 ·로 이어진 범위의 끝 자리를 읽는다."""
        gap = _RANGE_GAP.match(text, end)
        if gap is None:
            return spot, end, None
        chain = _chain_at(text, gap.end())
        if chain is None:
            return spot, end, None
        tail, tail_end = chain
        # 끝 자리에 빠진 윗자리는 처음 자리에서 가져온다.
        tail.law = spot.law
        if not tail.article:
            tail.article = spot.article
            if not tail.paragraph:
                tail.paragraph = spot.paragraph
            if not tail.item and tail.subitem:
                tail.item = spot.item
        if not tail.article:
            return spot, end, None
        tail.certain = spot.certain
        tail.reason = spot.reason
        closing = _RANGE_END.match(text, tail_end)
        if closing:
            tail_end = closing.end()
        return spot, tail_end, tail


def _skip_space(text: str, at: int) -> int:
    """공백을 건너뛴 위치를 돌려준다."""
    while at < len(text) and text[at].isspace():
        at += 1
    return at


def _scan(text: str, kind: str, place: str, law_name: str, known: set[str]) -> list[Citation]:
    """행 하나의 글에서 인용을 찾는다. 머리말은 인용이 아니다."""
    body = text
    if kind == "조":
        head = _HEADING_HEAD.match(body)
        own = _spot_of_place(place).article
        if head is not None and own and head.group().strip().startswith(own):
            body = " " * len(head.group()) + body[head.end() :]
    else:
        body = _ROW_HEAD.sub(lambda m: " " * len(m.group()), body, count=1)
    return _Scanner(place, law_name, known).scan(body)
