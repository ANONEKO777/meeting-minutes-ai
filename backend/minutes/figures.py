"""The numbers in a text, however they are written: 一百二十萬, 120 萬 and 1,200,000 are one."""

from __future__ import annotations

import re

_DIGITS = {char: value for value, char in enumerate("零一二三四五六七八九")} | {"〇": 0, "兩": 2}
_UNITS = {"十": 10, "百": 100, "千": 1000}
_WRITTEN = re.compile(r"[零〇一二兩三四五六七八九十百千萬]+|\d[\d,]*(?:\.\d+)?(?: ?[十百千萬])*")
_NOT_A_FIGURE = re.compile(
    r"百分之|百分點|第[一二三四五六七八九十]+|千萬(?:不|別|要)|萬一|十分|一[直起定般樣些下個種]"
)
_ONE = re.compile(r"(?<![十百千零〇])一(?=[號日月成折])|(?<![\d.,])1(?![\d.,])")
"""A 一 that does count: 六月一號 and 六月三號 are two dates."""


def figures(text: str) -> set[float]:
    """Every number of 2 or more. 一 is left out, because most of the time it counts nothing."""
    found = {_value(each) for each in _WRITTEN.findall(_NOT_A_FIGURE.sub(" ", text))}
    return {value for value in found if value >= 2}


def unsaid(claim: str, said: str) -> set[float]:
    """The numbers of `claim` that `said` does not hold. People leave out a 萬 that is clear."""
    known = figures(said)
    return {each for each in figures(claim) if each not in known and each / 10_000 not in known}


def at_odds(one: str, other: str) -> bool:
    """Whether each text has a number that the other lacks. A number that only one of them states
    is a detail: the model writes it in one run and leaves it out in the next."""
    first, second = _ONE.search(one) is not None, _ONE.search(other) is not None
    return bool(
        (unsaid(one, other) or first and not second)
        and (unsaid(other, one) or second and not first)
    )


def _value(written: str) -> float:
    if match := re.match(r"\d[\d,]*(?:\.\d+)?", written):
        value = float(match[0].replace(",", ""))
        for unit in written[match.end() :].replace(" ", ""):
            value *= 10_000 if unit == "萬" else _UNITS[unit]
        return value
    if not re.search("[十百千萬]", written):
        return float("".join(str(_DIGITS[char]) for char in written))
    high, _, low = written.rpartition("萬")
    if not high:
        return _below_ten_thousand(low)
    if len(low) == 1 and low in _DIGITS:
        return _below_ten_thousand(high) * 10_000 + _DIGITS[low] * 1000
    return _below_ten_thousand(high) * 10_000 + _below_ten_thousand(low)


def _below_ten_thousand(written: str) -> float:
    total, digit, unit = 0, 0, 1
    for char in written:
        if char in _UNITS:
            unit = _UNITS[char]
            total += (digit or 1) * unit
            digit = 0
        elif char in _DIGITS:
            digit = _DIGITS[char]
            unit = 1 if digit == 0 else unit
    # 兩百五 is 250, and 兩百零五 is 205.
    return total + digit * (unit // 10 if unit > 10 else 1)
