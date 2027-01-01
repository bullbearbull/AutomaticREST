"""표 칸 값이 스프레드시트에서 수식으로 실행되지 않게 막는 규칙."""

from __future__ import annotations

import re

# 스프레드시트(엑셀·Numbers 등)가 칸 값을 수식으로 읽기 시작하는 첫 글자.
# 줄바꿈(LF)도 탭·CR과 같이 앞에 오면 건너뛰고 그 뒤 글자를 수식으로 읽는다.
# 전각 등호·더하기·빼기·골뱅이도 일부 환경에서는 같은 수식 시작 글자로 읽는다.
_SPREADSHEET_FORMULA_STARTS = (
    "=",
    "+",
    "-",
    "@",
    "\t",
    "\r",
    "\n",
    "\uff1d",
    "\uff0b",
    "\uff0d",
    "\uff20",
)
# 앞 공백과 함께 건너뛰고 그 뒤 글자를 보는 제어 문자와 보이지 않는 글자.
# NUL을 비롯한 제어 문자나 BOM·너비 없는 공백 뒤의 수식을 놓치지 않기 위해서다.
_LEADING_SKIP_RE = re.compile(r"^[\s\x00-\x1f\x7f-\x9f\u200b-\u200d\u2060\ufeff]+")
# 전각 숫자는 반각으로 바꿔 그냥 숫자인지 같은 규칙으로 본다.
_FULL_WIDTH_NUMBER = str.maketrans(
    "\uff0b\uff0d\uff10\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19\uff0c\uff0e\uff05",
    "+-0123456789,.%",
)
# 위 글자로 시작해도 그냥 숫자인 값(-1,234 · +5% · -3.5 · -.5)은 숫자로 남긴다.
# 예외는 일부러 좁게 둔다. 지수 표기(-1e5)는 예외에 넣지 않아 앞에 '가 붙는다.
_PLAIN_NUMBER_RE = re.compile(
    r"[+-]?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)%?"
)


def spreadsheet_safe_cell(value: str) -> str:
    """표 칸 값이 스프레드시트에서 수식으로 실행되지 않도록 앞에 ``'``를 붙인다.

    ``=``, ``+``, ``-``, ``@``와 그 전각 글자, 탭, CR, LF로 시작하는 값에만 붙인다.
    앞에 빈칸 같은 공백이 있어도 스프레드시트는 공백을 건너뛰고 그 뒤 글자를 읽으므로,
    앞 공백·제어 문자·보이지 않는 글자를 뺀 값으로 같은 규칙을 본다. ``-1,234``·
    ``+5%`` 같은 숫자와 빈칸 표시로 쓰는 ``-`` 하나는 앞뒤 공백이 있어도 그대로 둔다.
    """
    # 탭·CR·LF로 시작하는 값은 뒤에 무엇이 오든 지금처럼 막는다.
    if value.startswith(("\t", "\r", "\n")):
        return "'" + value
    probe = _LEADING_SKIP_RE.sub("", value) or value
    if not probe.startswith(_SPREADSHEET_FORMULA_STARTS):
        return value
    core = probe.rstrip().translate(_FULL_WIDTH_NUMBER)
    if core == "-" or _PLAIN_NUMBER_RE.fullmatch(core):
        return value
    return "'" + value
