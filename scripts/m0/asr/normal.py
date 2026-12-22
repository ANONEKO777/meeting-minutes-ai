"""The form in which reference and recognised text are compared.

Both sides become Simplified (`t2s`), lower case, letters and digits only. Arabic numbers become
Chinese numerals, because the references spell numbers out and the engines write digits: without
this the score would measure formatting. 兩 becomes 二 and 幺 becomes 一 on both sides, because a
digit does not say which was spoken.
"""

from __future__ import annotations

import re
import unicodedata
from functools import cache
from typing import Any

import opencc_purepy

FILLERS = frozenset("嗯呃额啊哦噢喔唉哎诶欸呀哈唔嘿")
_DIGITS = "零一二三四五六七八九"
_NUMBER = re.compile(r"(\d[\d,]*)(\.\d+)?(%)?(年)?")
_SAME = str.maketrans({"两": "二", "〇": "零", "幺": "一", "○": "零"})


@cache
def _converter(config: str) -> Any:
    return opencc_purepy.OpenCC(config)


def convert(text: str, config: str) -> str:
    return str(_converter(config).convert(text))


def _below_10000(value: int) -> str:
    out, skipped = "", False
    for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        digit = value // unit % 10
        if digit:
            out += ("零" if skipped and out else "") + _DIGITS[digit] + name
            skipped = False
        else:
            skipped = True
    return out


def cardinal(value: int) -> str:
    if value == 0:
        return "零"
    out = ""
    for unit, name in ((10**8, "亿"), (10**4, "万"), (1, "")):
        part = value // unit % 10**4
        if part:
            out += ("零" if out and part < 1000 else "") + _below_10000(part) + name
    return out[1:] if out.startswith("一十") else out


def _spoken(match: re.Match[str]) -> str:
    whole, fraction, percent, year = match.groups()
    digits = whole.replace(",", "")
    by_digit = digits.startswith("0") and len(digits) > 1 or len(digits) > 8
    if by_digit or (year and len(digits) in (2, 4)):
        text = "".join(_DIGITS[int(d)] for d in digits)
    else:
        text = cardinal(int(digits))
    if fraction:
        text += "点" + "".join(_DIGITS[int(d)] for d in fraction[1:])
    return ("百分之" if percent else "") + text + (year or "")


def normal_from(text: str) -> tuple[str, list[int]]:
    """The compared form, and for each of its characters the index in `text` it came from. Every
    numeral of a number points at the number's first digit."""
    pairs = [(c, i) for i, char in enumerate(text) for c in unicodedata.normalize("NFKC", char)]
    plain = convert("".join(c for c, _ in pairs), "t2s").casefold()
    if len(plain) != len(pairs):
        raise ValueError(f"t2s changed the length of {text!r}")
    out, source, at = "", list[int](), 0

    def add(piece: str, sources: list[int]) -> None:
        nonlocal out
        for char, index in zip(piece.translate(_SAME), sources, strict=True):
            if unicodedata.category(char)[0] in "LN":
                out += char
                source.append(index)

    for match in _NUMBER.finditer(plain):
        add(plain[at : match.start()], [i for _, i in pairs[at : match.start()]])
        spoken = _spoken(match)
        add(spoken, [pairs[match.start()][1]] * len(spoken))
        at = match.end()
    add(plain[at:], [i for _, i in pairs[at:]])
    return out, source


def normal(text: str) -> str:
    return normal_from(text)[0]
