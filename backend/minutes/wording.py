"""The writing of a text the model made: Traditional characters and Taiwan's words."""

from __future__ import annotations

import re
from functools import cache
from typing import Protocol

_LAST_FREQUENT_BIG5 = 0xC67E
"""Big5 gives its lowest codes to the characters Taiwan uses often."""

_PROJECT = (
    "延後|延期|延遲|延誤|進度|進展|經理|管理|時程|排程|團隊|成員|負責人|計畫|計劃|上線|開發|預算|"
    "目標|啟動|結案|完成|整體|需求|交付|範圍"
)
_TAIWAN_WORDS = {
    # 項目 is also Taiwan's word for one of a list, as in 檢查項目, so only a project is changed.
    rf"(?<=[本該此])項目|(?<=[這整]個)項目|項目(?={_PROJECT})": "專案",
    "視頻(?=會議|通話)": "視訊",
    "(?<!巡)視頻(?!率)": "影片",
    "音頻": "音訊",
    "軟件": "軟體",
    "硬件": "硬體",
    "固件": "韌體",
    "服務器": "伺服器",
    "數據庫": "資料庫",
    "網絡": "網路",
    "信息": "資訊",
    "短信": "簡訊",
    "用戶(?!端)": "使用者",
    "默認": "預設",
    "反饋": "回饋",
    "屏幕": "螢幕",
    "打印": "列印",
    "鏈接": "連結",
    "文件夾": "資料夾",
    "文檔": "文件",
    "登錄": "登入",
    "賬(?=[號戶單])": "帳",
    "激活": "啟用",
    "內存": "記憶體",
    "硬盤": "硬碟",
    "兼容": "相容",
    "性能": "效能",
    "實時": "即時",
    "智能": "智慧",
    "運營": "營運",
    "營銷": "行銷",
    "優先級": "優先順序",
    "質量": "品質",
    "調研": "調查",
}
"""Patterns of words Taiwan does not use, and what it says. Words both sides of the strait use in
different ways, such as 數據, 程序 and 代碼, are left alone."""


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
        text = re.sub(mainland, lambda m, t=taiwan: m[0] if m[0] in spoken else t, text)
    return text


def pairs(text: str) -> set[str]:
    """The neighbouring characters of `text`, without its marks and spaces."""
    letters = "".join(char for char in text.casefold() if char.isalnum())
    return {letters[at : at + 2] for at in range(len(letters) - 1)}


def likeness(one: str, other: str) -> float:
    """From 0 for texts that share no pair of characters to 1 for the same pairs."""
    first, second = pairs(one), pairs(other)
    return 2 * len(first & second) / (len(first) + len(second)) if first and second else 0.0
