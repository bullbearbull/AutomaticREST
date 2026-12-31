"""법령 별표·서식 목록과 파일을 법제처 API에서 받는다."""

import os
import re
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from automaticrest.collect.client import (
    ApiConnectionError,
    ApiError,
    ApiResponseTooLargeError,
    RateLimiter,
    Transport,
    check_page_echo,
    check_page_limit,
    decode_json_object,
    mask_secret_in_rows,
    masked_errors,
    pages_for,
    write_rows_csv,
)
from automaticrest.collect.presets.law_go_kr import (
    _UNREADABLE_RESPONSE,
    ACCESS_DENIED,
    BASE_URL,
    SERVICE,
    LawClient,
    _check_scope,
    _envelope_text,
    _int_field,
    _nested_envelope_text,
    _Page,
    _positive,
    _xml_envelope_text,
)

FIELDS = (
    "별표일련번호",
    "관련법령일련번호",
    "관련법령ID",
    "별표명",
    "관련법령명",
    "별표번호",
    "별표종류",
    "소관부처명",
    "공포일자",
    "공포번호",
    "제개정구분명",
    "법령종류",
    "별표서식파일링크",
    "별표서식PDF파일링크",
    "별표법령상세링크",
)
ROW_FIELDS = frozenset(FIELDS)
SOURCE = "법제처 국가법령정보센터"


class LawTableClient(LawClient):
    """법령 별표·서식 목록과 첨부 파일을 가져온다."""

    def search(  # type: ignore[override]
        self,
        query: str,
        search_scope: int = 2,
        kind: int | None = None,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        """별표·서식 목록을 모든 쪽에 걸쳐 모은다."""
        if not isinstance(query, str):
            raise ValueError("검색어는 문자열이어야 합니다.")
        params = {
            "target": "licbyl",
            "type": "JSON",
            "search": str(_check_scope(search_scope)),
            "query": query,
            "display": "100",
        }
        if kind is not None:
            if isinstance(kind, bool) or not isinstance(kind, int) or kind not in (1, 2, 3, 4, 5):
                raise ValueError("종류는 1부터 5까지의 정수여야 합니다.")
            params["knd"] = str(kind)
        limit = None if max_rows is None else _positive(max_rows, "max_rows")
        rows: list[dict[str, Any]] = []
        page_no = 1
        while True:
            page = self._fetch_page({**params, "page": str(page_no)})
            check_page_echo(SERVICE, "page", page_no, page.page_no, has_rows=bool(page.rows))
            rows.extend(page.rows)
            if limit is not None and len(rows) >= limit:
                return rows[:limit]
            if not page.rows or page.total_count is None or page_no * 100 >= page.total_count:
                return rows
            next_page = page_no + 1
            last_page = pages_for(page.total_count, 100)
            if limit is not None:
                last_page = min(last_page, pages_for(limit, 100))
            check_page_limit(SERVICE, next_page, last_page)
            page_no = next_page

    def download(self, row: dict[str, Any], out_dir: Path, pdf: bool = True) -> Path:
        """별표·서식 파일을 안전한 이름으로 내려받아 원자적으로 저장한다."""
        number = _number(row.get("별표일련번호"))
        link = row.get("별표서식PDF파일링크" if pdf else "별표서식파일링크")
        url = _file_url(link)
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(url, self._timeout)
            if status != 200:
                code = ACCESS_DENIED if status == 403 else str(status)
                raise ApiError(SERVICE, code, _UNREADABLE_RESPONSE, status=status)
        suffix = _suffix(body)
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{number}{suffix}"
        fd, temp_name = tempfile.mkstemp(prefix=f".{number}.", dir=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, target)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
        return target

    def _fetch_page(self, params: dict[str, str]) -> _Page:
        query = urllib.parse.urlencode({"OC": self._api_key.secret, **params})
        with masked_errors(self._api_key.secret):
            self._limiter.wait()
            status, body = self._transport(f"{BASE_URL}/lawSearch.do?{query}", self._timeout)
            payload = _payload(body, status)
            objects = _dicts(payload)
            if not any((ROW_FIELDS | {"totalCnt"}).intersection(item) for item in objects):
                raise _invalid()
            rows = [dict(item) for item in objects if ROW_FIELDS.intersection(item)]
            section = next((item for item in objects if "totalCnt" in item or "page" in item), {})
            total = _int_field(section, "totalCnt", status)
            page_no = _int_field(section, "page", status)
            if not rows and total:
                raise _invalid()
            rows = mask_secret_in_rows(rows, self._api_key.secret)
        for row in rows:
            _normalize(row)
        return _Page(rows=rows, total_count=total, page_no=page_no)


def collect_law_tables(
    out_dir: Path,
    query: str,
    search_scope: int = 2,
    kind: int | None = None,
    max_rows: int | None = None,
    files: bool = False,
    *,
    oc: str | None = None,
    transport: Transport | None = None,
    limiter: RateLimiter | None = None,
    pdf: bool = True,
) -> Path:
    """목록 CSV를 저장하고 files가 참이면 첨부 파일도 내려받는다."""
    client = LawTableClient(oc, transport=transport, limiter=limiter)
    rows = client.search(query, search_scope, kind, max_rows)
    for row in rows:
        row["파일"] = ""
        row["파일오류"] = ""
    if files:
        directory = Path(out_dir) / "law_tables"
        saved: dict[str, str] = {}
        failed: dict[tuple[str, str], str] = {}
        link_field = "별표서식PDF파일링크" if pdf else "별표서식파일링크"
        for row in rows:
            try:
                number = _number(row.get("별표일련번호"))
            except ValueError as exc:
                row["파일오류"] = str(exc)
                continue
            # 같은 일련번호는 같은 파일이다. 실패는 링크까지 같을 때만 다시 시도하지 않는다.
            attempt = (number, str(row.get(link_field)))
            if number in saved:
                row["파일"] = saved[number]
                continue
            if attempt in failed:
                row["파일오류"] = failed[attempt]
                continue
            try:
                path = client.download(row, directory, pdf=pdf)
            except ApiError as exc:
                if exc.code == ACCESS_DENIED:
                    raise
                row["파일오류"] = str(exc)
            except (ApiConnectionError, ApiResponseTooLargeError, OSError, ValueError) as exc:
                row["파일오류"] = str(exc)
            else:
                row["파일"] = saved[number] = path.relative_to(out_dir).as_posix()
                continue
            failed[attempt] = row["파일오류"]
    return write_rows_csv(rows, Path(out_dir) / "law_tables.csv")


def _number(value: object) -> str:
    token = (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )
    if re.fullmatch(r"[0-9]+", token, re.ASCII) is None:
        raise ValueError("별표 일련번호가 올바르지 않습니다.")
    return token


def _file_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("파일 링크가 없습니다.")
    parsed = urllib.parse.urlsplit(urllib.parse.urljoin(BASE_URL, value.strip()))
    if (
        parsed.scheme != "https"
        or parsed.hostname != "www.law.go.kr"
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ApiError(SERVICE, "invalid-response", "파일 주소가 올바르지 않습니다.", status=200)
    return urllib.parse.urlunsplit(parsed)


def _suffix(body: bytes) -> str:
    if body.startswith(b"%PDF"):
        return ".pdf"
    if body.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return ".hwp"
    if body.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return ".hwpx"
    raise ApiError(SERVICE, "invalid-response", "지원하지 않는 파일 형식입니다.", status=200)


def _dicts(value: object) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            objects.append(node)
            pending.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            pending.extend(reversed(node))
    return objects


def _payload(body: bytes, status: int) -> dict[str, Any]:
    payload = decode_json_object(body)
    if status != 200:
        message = (
            _xml_envelope_text(body)
            if payload is None
            else _envelope_text(payload) or _nested_envelope_text(payload)
        )
        raise ApiError(SERVICE, str(status), message or _UNREADABLE_RESPONSE, status=status)
    if payload is None:
        envelope = _xml_envelope_text(body)
        if envelope is not None:
            raise ApiError(SERVICE, ACCESS_DENIED, envelope, status=status)
        raise _invalid()
    message = _envelope_text(payload) or _nested_envelope_text(payload)
    if message is not None:
        raise ApiError(SERVICE, ACCESS_DENIED, message, status=status)
    return payload


def _invalid() -> ApiError:
    return ApiError(SERVICE, "invalid-response", _UNREADABLE_RESPONSE, status=200)


def _normalize(row: dict[str, Any]) -> None:
    for name in FIELDS:
        if row.get(name) is None:
            row[name] = ""
    row["출처"] = SOURCE
