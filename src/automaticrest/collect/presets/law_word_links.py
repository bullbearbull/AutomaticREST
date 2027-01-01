"""국가법령정보 용어 연계 프리셋 — 일상용어와 법령용어·조문의 연결 수집.

받은 자료를 쓸 때는 출처를 표시한다. 요청을 보내는 IP나 도메인을 등록해야 한다.
필드는 이름으로 찾고 공백 유무를 모두 받는다.
찾는 것이 없으면 서비스는 안내 글만 보낸다. 오류가 아니라 빈 목록으로 돌려준다.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from automaticrest.collect import client as c
from automaticrest.collect.presets import law_go_kr as law
from automaticrest.collect.presets.law_rulings import _NO_ITEM_KEY, _NO_ITEM_NOTICE

SERVICE = law.SERVICE
BASE_URL = law.BASE_URL
KEY_ENV_VAR = law.KEY_ENV_VAR
SEARCH_PATH = law.SEARCH_PATH
SERVICE_PATH = "/lawService.do"
DISPLAY = 100
SOURCE_COLUMN = "출처"
SOURCE_VALUE = "법제처 국가법령정보센터"
TERM_COLUMN = "검색어"
ORDER_COLUMN = "순서"
_UNREADABLE = "응답을 해석하지 못했습니다."

#: 용어관계 코드와 이름. 반의어는 같은 뜻이 아니다.
RELATIONS = {
    "140301": "동의어",
    "140302": "반의어",
    "140303": "상위어",
    "140304": "하위어",
    "140305": "연관어",
}

# 칸 이름은 공백을 뺀 모양으로 통일한다. 서비스의 `출처`는 `용어출처`로 담는다.
_EVERYDAY_FIELDS = ("일상용어id", "일상용어명", "용어출처", "용어간관계링크")
_LINK_FIELDS = (
    "일상용어명",
    "법령용어명",
    "연계용어id",
    "비고",
    "용어관계코드",
    "용어관계",
    "용어출처",
    "용어간관계링크",
    "조문간관계링크",
)
_ARTICLE_FIELDS = (
    "법령용어id",
    "법령용어명",
    "비고",
    "연계법령id",
    "법령명",
    "조번호",
    "조가지번호",
    "조문내용",
    "용어구분코드",
    "용어구분",
)
_TERM_IN_FIELDS = (
    "법령명",
    "조번호",
    "조가지번호",
    "조문내용",
    "연계용어id",
    "법령용어명",
    "비고",
    "용어구분코드",
    "용어구분",
)
# 연계 행으로 볼 필드. 부모에도 올 수 있는 이름과 `비고`는 연계 행의 표시가 아니다.
_LINK_ITEM_FIELDS = frozenset({"연계용어id", "용어관계코드", "용어관계"})
_ARTICLE_ITEM_FIELDS = frozenset({"연계법령id", "조번호", "조문내용", "용어구분코드"})
_TERM_IN_ITEM_FIELDS = frozenset({"연계용어id", "법령용어명", "용어구분코드"})
_EVERYDAY_ITEM_FIELDS = frozenset({"일상용어id", "일상용어명"})


class WordLinkClient:
    """일상용어·법령용어·조문 사이의 연결을 평평한 행으로 받는다."""

    def __init__(
        self,
        oc: str | None = None,
        *,
        transport: c.Transport | None = None,
        limiter: c.RateLimiter | None = None,
        timeout: float = 30.0,
    ) -> None:
        """OC를 정하고 전송·간격 제한 도구를 준비한다."""
        self._api_key = c.resolve_api_key(oc, KEY_ENV_VAR)
        self._transport: c.Transport = c.urllib_transport if transport is None else transport
        self._limiter = c.RateLimiter() if limiter is None else limiter
        self._timeout = timeout

    def __repr__(self) -> str:
        """OC 값은 끝자리도 보이지 않게 모두 가린다."""
        return f"WordLinkClient(oc={c.MASK})"

    def everyday_words(self) -> list[dict[str, Any]]:
        """일상용어 목록 전체를 쪽을 넘겨 가며 한 낱말에 한 행으로 받는다."""
        rows: list[dict[str, Any]] = []
        page_no = 1
        while True:
            payload = self._get(
                SEARCH_PATH,
                {
                    law.TARGET_PARAM: "dlytrm",
                    law.DISPLAY_PARAM: str(DISPLAY),
                    law.PAGE_PARAM: str(page_no),
                },
            )
            total = _total_count(payload)
            items = _items(payload, _EVERYDAY_ITEM_FIELDS, _EVERYDAY_FIELDS)
            if not items and total not in (None, 0) and not rows:
                raise _invalid("응답에서 일상용어 목록을 찾지 못했습니다.")
            page_rows = [
                _row(item, _EVERYDAY_FIELDS, len(rows) + i + 1) for i, item in enumerate(items)
            ]
            c.check_page_echo(SERVICE, "page", page_no, _page_echo(payload), has_rows=bool(items))
            rows.extend(page_rows)
            if not items or total is None or page_no * DISPLAY >= total:
                return c.mask_secret_in_rows(rows, self._api_key.secret)
            next_page = page_no + 1
            c.check_page_limit(SERVICE, next_page, c.pages_for(total, DISPLAY))
            page_no = next_page

    def legal_terms_for(self, word: str) -> list[dict[str, Any]]:
        """일상용어 하나에 연결된 법령용어를 연결마다 한 행으로 받는다."""
        return self._links("dlytrmRlt", word)

    def everyday_words_for(self, term: str) -> list[dict[str, Any]]:
        """법령용어 하나에 연결된 일상용어를 연결마다 한 행으로 받는다."""
        return self._links("lstrmRlt", term)

    def articles_for(self, term: str) -> list[dict[str, Any]]:
        """법령용어 하나가 쓰인 조문을 조문마다 한 행으로 받는다."""
        token = _check_word(term)
        payload = self._get(SERVICE_PATH, {law.TARGET_PARAM: "lstrmRltJo", law.QUERY_PARAM: token})
        if _nothing_found(payload):
            return []
        items = _items(payload, _ARTICLE_ITEM_FIELDS, _ARTICLE_FIELDS, parent="법령용어명")
        rows = [_row(item, _ARTICLE_FIELDS, i + 1, token) for i, item in enumerate(items)]
        return c.mask_secret_in_rows(rows, self._api_key.secret)

    def terms_in(self, law_id: str, article: int, branch: int = 0) -> list[dict[str, Any]]:
        """법령 조문 하나에 든 법령용어를 용어마다 한 행으로 받는다."""
        checked_id = _check_law_id(law_id)
        jo = _check_article(article, branch)
        payload = self._get(
            SERVICE_PATH,
            {law.TARGET_PARAM: "joRltLstrm", "ID": checked_id, "JO": jo},
        )
        if _nothing_found(payload):
            return []
        items = _items(payload, _TERM_IN_ITEM_FIELDS, _TERM_IN_FIELDS, parent="법령명")
        rows = []
        for i, item in enumerate(items):
            row = _row(item, _TERM_IN_FIELDS, i + 1)
            rows.append({"법령ID": checked_id, **row})
        return c.mask_secret_in_rows(rows, self._api_key.secret)

    def _links(self, target: str, word: str) -> list[dict[str, Any]]:
        """용어 연계 응답을 연결마다 한 행으로 바꾼다."""
        token = _check_word(word)
        payload = self._get(SERVICE_PATH, {law.TARGET_PARAM: target, law.QUERY_PARAM: token})
        if _nothing_found(payload):
            return []
        linked = "법령용어명" if target == "dlytrmRlt" else "일상용어명"
        parent = "일상용어명" if target == "dlytrmRlt" else "법령용어명"
        items = _items(payload, _LINK_ITEM_FIELDS | {linked}, _LINK_FIELDS, parent=parent)
        rows = [_row(item, _LINK_FIELDS, i + 1, token) for i, item in enumerate(items)]
        return c.mask_secret_in_rows(rows, self._api_key.secret)

    def _get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        """한 번 요청하고 오류 모양이면 `ApiError`로 멈춘다."""
        query = {law.KEY_PARAM: self._api_key.secret, **params, law.TYPE_PARAM: law.OUTPUT_TYPE}
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(query)}"
        with c.masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            payload = c.decode_json_object(body)
            envelope = _error_text(payload)
            if status != law.HTTP_OK:
                raise c.ApiError(SERVICE, str(status), envelope or _UNREADABLE, status=status)
            if payload is None:
                raise c.ApiError(SERVICE, law.INVALID_RESPONSE, _UNREADABLE, status=status)
            if envelope is not None:
                raise c.ApiError(SERVICE, law.ACCESS_DENIED, envelope, status=status)
            return payload


def synonyms(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """동의어 연결만 남긴다. 반의어는 절대 같은 뜻으로 보지 않는다."""
    return [row for row in rows if _relation_is(row, "140301")]


def antonyms(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """반의어 연결만 남긴다."""
    return [row for row in rows if _relation_is(row, "140302")]


def wider_terms(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """상위어 연결만 남긴다. 관계 이름은 연결된 용어가 검색어보다 넓다는 뜻으로 본다(짐작)."""
    return [row for row in rows if _relation_is(row, "140303")]


def narrower_terms(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """하위어 연결만 남긴다. 관계 이름은 연결된 용어가 검색어보다 좁다는 뜻으로 본다(짐작)."""
    return [row for row in rows if _relation_is(row, "140304")]


def related_terms(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """연관어 연결만 남긴다."""
    return [row for row in rows if _relation_is(row, "140305")]


def collect_word_links(
    out_dir: Path,
    words: Sequence[str] | None = None,
    law_id: str | None = None,
    articles: Sequence[int | tuple[int, int]] | None = None,
    *,
    oc: str | None = None,
    transport: c.Transport | None = None,
    limiter: c.RateLimiter | None = None,
) -> Path:
    """연결을 모아 `word_links.csv`와 `term_articles.csv`로 저장하고 폴더를 돌려준다.

    `words`가 없으면 일상용어 목록 전체를 돈다. 연결된 법령용어의 조문도 모으고,
    `law_id`와 `articles`(조 번호나 (조, 가지) 쌍)를 주면 그 조문의 용어도
    `term_articles.csv`에 더한다. 낱말 하나가 실패하면 오류 종류를
    `word_links_failed.csv`에 적고 계속하지만, 키가 틀리면 바로 멈춘다.
    """
    names = None if words is None else _word_names(words)
    article_pairs = _article_pairs(law_id, articles)
    client = WordLinkClient(oc, transport=transport, limiter=limiter)
    if names is None:
        listed = client.everyday_words()
        # 앞뒤 공백만 다른 이름은 같은 낱말로 보고, 공백뿐인 이름은 건너뛴다.
        names = [str(row["일상용어명"]).strip() for row in listed]
        names = list(dict.fromkeys(name for name in names if name))
    links: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for name in names:
        try:
            links.extend(client.legal_terms_for(name))
        except c.ApiError as exc:
            if exc.code == law.ACCESS_DENIED:
                raise
            failed.append(_failed_row(name, exc))
    term_articles: list[dict[str, Any]] = []
    # 연계된 법령용어명도 앞뒤 공백을 다듬어 겹친 것을 한 번만 받는다.
    terms = [str(r["법령용어명"]).strip() for r in links]
    terms = list(dict.fromkeys(term for term in terms if term))
    for term in terms:
        try:
            term_articles.extend(client.articles_for(term))
        except c.ApiError as exc:
            if exc.code == law.ACCESS_DENIED:
                raise
            failed.append(_failed_row(term, exc))
    if law_id is not None:
        for article, branch in article_pairs:
            try:
                term_articles.extend(client.terms_in(law_id, article, branch))
            except c.ApiError as exc:
                if exc.code == law.ACCESS_DENIED:
                    raise
                place = f"{law_id} 제{article}조" + (f"의{branch}" if branch else "")
                failed.append(_failed_row(place, exc))
    folder = Path(out_dir)
    c.write_rows_csv(links, folder / "word_links.csv")
    c.write_rows_csv(term_articles, folder / "term_articles.csv")
    if failed:
        c.write_rows_csv(failed, folder / "word_links_failed.csv")
    return folder


def _failed_row(name: str, exc: c.ApiError) -> dict[str, Any]:
    """실패한 낱말과 오류 종류만 적는다. 오류 글은 싣지 않는다."""
    return {TERM_COLUMN: name, "오류종류": exc.code, SOURCE_COLUMN: SOURCE_VALUE}


def _relation_is(row: Mapping[str, Any], code: str) -> bool:
    """코드와 이름이 서로 어긋나지 않을 때만 그 관계로 본다."""
    row_code = str(row.get("용어관계코드") or "").strip()
    row_word = str(row.get("용어관계") or "").strip()
    return (
        row_code in ("", code)
        and row_word in ("", RELATIONS[code])
        and code
        in (
            row_code,
            _code_for(row_word),
        )
    )


def _code_for(word: str) -> str:
    """관계 이름의 코드를 찾는다."""
    return next((code for code, name in RELATIONS.items() if name == word), "")


def _nothing_found(payload: Mapping[str, Any]) -> bool:
    """`일치하는 … 없습니다`라는 안내 글만 온 응답인지 본다."""
    notice = payload.get(_NO_ITEM_KEY)
    return (
        len(payload) == 1 and isinstance(notice, str) and _NO_ITEM_NOTICE.search(notice) is not None
    )


def _items(
    payload: dict[str, Any],
    item_fields: frozenset[str],
    fields: Sequence[str],
    parent: str | None = None,
) -> list[dict[str, Any]]:
    """이름으로 찾은 연계 객체들을 부모 필드와 합쳐 돌려준다.

    정해진 필드가 하나도 없으면 `ApiError`다. 부모 이름만 있고 연계가 없으면
    연결이 없는 것으로 보고 빈 목록이다.
    """
    known = set(fields) | {"검색결과개수", "page", "numOfRows"}
    if not _has_named(payload, known):
        raise _invalid("응답에 정해진 필드가 없습니다.")
    found: list[dict[str, Any]] = []
    _walk(payload, {}, item_fields, found)
    if found:
        return found
    if parent is not None and _has_named(payload, {parent}):
        return []
    if _total_count(payload) == 0 or _has_empty_list(payload):
        return []
    raise _invalid("응답에서 연계 목록을 찾지 못했습니다.")


def _walk(
    node: Any,
    context: dict[str, Any],
    item_fields: frozenset[str],
    found: list[dict[str, Any]],
) -> None:
    """객체와 목록을 내려가며 연계 객체를 모으고 부모 값을 물려준다."""
    if isinstance(node, list):
        for child in node:
            before = len(found)
            _walk(child, context, item_fields, found)
            # 연계 목록의 항목은 하나도 조용히 버리지 않는다. 빈 연계만 지나간다.
            if len(found) == before and child not in (None, {}) and not _has_empty_list(child):
                raise _invalid("응답 목록에 읽지 못한 항목이 있습니다.")
        return
    if not isinstance(node, dict):
        return
    columnar = _columnar(node, item_fields)
    if columnar is not None:
        found.extend({**context, **item} for item in columnar)
        return
    scalars: dict[str, Any] = {}
    containers: list[Any] = []
    for key, value in node.items():
        name = _column_name(str(key))
        if isinstance(value, (dict, list)) and _contains_item(value, item_fields):
            containers.append(value)
        else:
            scalars[name] = value
    here = {**context, **scalars}
    if containers:
        for child in containers:
            _walk(child, here, item_fields, found)
    elif item_fields & scalars.keys():
        found.append(here)


def _columnar(node: dict[str, Any], item_fields: frozenset[str]) -> list[dict[str, Any]] | None:
    """필드마다 목록이 온 모양이면 행 목록으로 바꾼다. 아니면 `None`이다."""
    columns = {
        _column_name(str(k)): v
        for k, v in node.items()
        if isinstance(v, list) and all(not isinstance(i, (dict, list)) for i in v)
    }
    if not columns or not (item_fields & columns.keys()):
        return None
    if len(columns) != len(node):
        raise _invalid("응답의 필드 모양이 섞여 있습니다.")
    lengths = {len(column) for column in columns.values()}
    if len(lengths) > 1:
        raise _invalid("응답의 필드 길이가 서로 다릅니다.")
    count = next(iter(lengths), 0)
    return [{name: column[i] for name, column in columns.items()} for i in range(count)]


def _contains_item(node: Any, item_fields: frozenset[str]) -> bool:
    """안에 연계 객체나 열 모양 필드가 있는지 본다."""
    if isinstance(node, list):
        return any(_contains_item(child, item_fields) for child in node)
    if not isinstance(node, dict):
        return False
    names = {_column_name(str(key)) for key in node}
    if item_fields & names:
        return True
    return any(_contains_item(value, item_fields) for value in node.values())


def _has_named(node: Any, names: set[str]) -> bool:
    """정해진 이름의 필드가 어디든 있는지 본다."""
    if isinstance(node, dict):
        return any(_column_name(str(k)) in names or _has_named(v, names) for k, v in node.items())
    if isinstance(node, list):
        return any(_has_named(child, names) for child in node)
    return False


def _has_empty_list(node: Any) -> bool:
    """빈 목록이 어디든 있는지 본다."""
    if isinstance(node, list):
        return not node or any(_has_empty_list(child) for child in node)
    if isinstance(node, dict):
        return any(_has_empty_list(value) for value in node.values())
    return False


def _total_count(payload: dict[str, Any]) -> int | None:
    """검색결과개수를 이름으로 찾아 정수로 읽는다."""
    value = _find_scalar(payload, "검색결과개수")
    if value is None:
        return None
    number = c.read_int(value)
    if number is None or number < 0:
        raise _invalid("검색결과개수가 숫자가 아닙니다.")
    return number


def _page_echo(payload: dict[str, Any]) -> int | None:
    """되돌려받은 쪽 번호를 이름으로 찾아 읽는다."""
    value = _find_scalar(payload, "page")
    return None if value is None else c.read_int(value)


def _find_scalar(node: Any, name: str) -> Any:
    """이름이 같은 첫 값을 어디서든 찾는다."""
    if isinstance(node, dict):
        for key, value in node.items():
            if _column_name(str(key)) == name and not isinstance(value, (dict, list)):
                return value
        for value in node.values():
            found = _find_scalar(value, name)
            if found is not None:
                return found
    elif isinstance(node, list):
        for child in node:
            found = _find_scalar(child, name)
            if found is not None:
                return found
    return None


def _row(
    item: Mapping[str, Any],
    fields: Sequence[str],
    order: int,
    term: str | None = None,
) -> dict[str, Any]:
    """연계 하나를 CSV 한 행으로 만든다. 없는 필드는 빈 문자열이다."""
    row: dict[str, Any] = {}
    if term is not None:
        row[TERM_COLUMN] = term
    row[ORDER_COLUMN] = order
    for name in fields:
        value = item.get(name)
        row[name] = "" if value is None else value
    if "용어관계코드" in row:
        _fill_relation(row)
    for name, value in item.items():
        if name not in row and name not in ("검색결과개수", "page", "numOfRows"):
            row[name] = "" if value is None else value
    row[SOURCE_COLUMN] = SOURCE_VALUE
    return row


def _fill_relation(row: dict[str, Any]) -> None:
    """관계 코드와 이름 중 빠진 쪽을 채운다. 있는 글은 바꾸지 않는다."""
    code = str(row.get("용어관계코드") or "").strip()
    word = str(row.get("용어관계") or "").strip()
    if code in RELATIONS and not word:
        row["용어관계"] = RELATIONS[code]
    if word and not code:
        row["용어관계코드"] = _code_for(word)


def _column_name(key: str) -> str:
    """필드 이름을 칸 이름으로 바꾼다. 공백을 빼고 서비스 출처는 따로 담는다."""
    name = key.replace(" ", "")
    return "용어출처" if name == SOURCE_COLUMN else name


def _error_text(mapping: Mapping[str, Any] | None) -> str | None:
    """바깥 객체 또는 `Response` 안쪽 객체의 오류 문구를 꺼낸다."""
    if mapping is None:
        return None
    text = law._envelope_text(mapping)
    if text is not None:
        return text
    nested = mapping.get("Response")
    return law._envelope_text(nested) if isinstance(nested, Mapping) else None


def _invalid(message: str) -> c.ApiError:
    """정해진 모양이 아닐 때의 오류를 만든다."""
    return c.ApiError(SERVICE, law.INVALID_RESPONSE, message)


def _check_word(word: str) -> str:
    """낱말 하나를 확인하고 앞뒤 공백을 다듬어 돌려준다."""
    if not isinstance(word, str):
        raise ValueError("낱말은 문자열이어야 합니다.")
    token = word.strip()
    if not token or "\n" in word or "\r" in word:
        raise ValueError("낱말이 비어 있거나 줄바꿈이 있습니다.")
    return token


def _word_names(words: Sequence[str]) -> list[str]:
    """낱말 목록을 확인해 겹친 것을 빼고 처음 나온 순서로 돌려준다."""
    if isinstance(words, (str, bytes, bytearray)) or not isinstance(words, Sequence):
        raise ValueError("낱말은 문자열 목록이어야 합니다.")
    names = list(dict.fromkeys(_check_word(word) for word in words))
    if not names:
        raise ValueError("낱말이 비어 있습니다.")
    return names


def _check_law_id(law_id: str) -> str:
    """법령ID가 여섯 자리 ASCII 숫자인지 확인한다."""
    token = law_id.strip() if isinstance(law_id, str) else ""
    if len(token) != 6 or not token.isascii() or not token.isdigit():
        raise ValueError("법령ID는 여섯 자리 숫자여야 합니다.")
    return token


def _check_article(article: int, branch: int) -> str:
    """조 번호와 가지번호를 여섯 자리 JO 값으로 만든다."""
    for value, label, limit in ((article, "조 번호", 9999), (branch, "가지번호", 99)):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
            raise ValueError(f"{label}가 올바르지 않습니다.")
    if article < 1:
        raise ValueError("조 번호가 올바르지 않습니다.")
    return f"{article:04d}{branch:02d}"


def _article_pairs(
    law_id: str | None,
    articles: Sequence[int | tuple[int, int]] | None,
) -> list[tuple[int, int]]:
    """조문 목록을 (조, 가지) 쌍으로 확인한다. 보내기 전에 모두 본다."""
    if articles is None:
        if law_id is not None:
            raise ValueError("법령ID와 함께 조문 목록이 필요합니다.")
        return []
    if law_id is None:
        raise ValueError("조문 목록과 함께 법령ID가 필요합니다.")
    _check_law_id(law_id)
    pairs: list[tuple[int, int]] = []
    for item in articles:
        pair = item if isinstance(item, tuple) else (item, 0)
        if len(pair) != 2:
            raise ValueError("조문은 조 번호나 (조, 가지) 쌍이어야 합니다.")
        _check_article(pair[0], pair[1])
        pairs.append((pair[0], pair[1]))
    if not pairs:
        raise ValueError("조문 목록이 비어 있습니다.")
    return pairs
