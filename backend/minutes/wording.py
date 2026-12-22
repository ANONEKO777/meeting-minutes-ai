"""The writing of a text the model made: Traditional characters and Taiwan's words."""

from __future__ import annotations

from functools import cache
from typing import Protocol

_LAST_FREQUENT_BIG5 = 0xC67E
"""Big5 gives its lowest codes to the characters Taiwan uses often."""

_TAIWAN_WORDS = {
    "視頻": "影片",
    "軟件": "軟體",
    "硬件": "硬體",
    "固件": "韌體",
    "服務器": "伺服器",
    "數據庫": "資料庫",
    "數據": "資料",
    "網絡": "網路",
    "信息": "資訊",
    "用戶": "使用者",
    "默認": "預設",
    "反饋": "回饋",
    "屏幕": "螢幕",
    "打印": "列印",
    "鏈接": "連結",
    "文檔": "文件",
    "短信": "簡訊",
    "質量": "品質",
    "渠道": "通路",
    "博主": "創作者",
}


class _Converter(Protocol):
    def convert(self, input_text: str) -> str: ...


@cache
def _to_taiwan() -> _Converter:
    from opencc_purepy import OpenCC

    return OpenCC("s2tw")


def _frequent_in_taiwan(char: str) -> bool:
    try:
        return int.from_bytes(char.encode("cp950"), "big") <= _LAST_FREQUENT_BIG5
    except UnicodeEncodeError:
        return False


def tidy(text: str, spoken: str) -> str:
    """`text` on one line, in Taiwan's writing. What the people in `spoken` said themselves stays.

    The converter reads everything as Simplified and would turn 干擾 into 幹擾, so a character that
    Taiwan uses often stays too."""
    text = " ".join(text.split())
    converted = _to_taiwan().convert(text)
    if len(converted) == len(text):
        text = "".join(
            before if before in spoken or _frequent_in_taiwan(before) else after
            for before, after in zip(text, converted, strict=True)
        )
    for mainland, taiwan in _TAIWAN_WORDS.items():
        if mainland not in spoken:
            text = text.replace(mainland, taiwan)
    return text


def pairs(text: str) -> set[str]:
    """The neighbouring characters of `text`, without its marks and spaces."""
    letters = "".join(char for char in text.casefold() if char.isalnum())
    return {letters[at : at + 2] for at in range(len(letters) - 1)}


def likeness(one: str, other: str) -> float:
    """From 0 for texts that share no pair of characters to 1 for the same pairs."""
    first, second = pairs(one), pairs(other)
    return 2 * len(first & second) / (len(first) + len(second)) if first and second else 0.0
