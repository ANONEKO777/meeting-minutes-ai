"""The characters a transcript is written in: Traditional, with no change of wording.

Both speech engines write Simplified characters for most speech, a Taiwanese speaker's included,
so the recognised text is converted right after recognition.
OpenCC's `s2tw` maps characters to the forms Taiwan writes and has no table of regional
vocabulary. The converter picks between the Traditional forms of one Simplified character (髮 or
發) by the words around it, so the words of a meeting are converted as one run of text and then cut
apart again.

`s2tw` assumes its input is Simplified. Many characters are both a Traditional character and a
Simplified form of other ones (游, 干, 出, 里), and its table of words is written in Simplified, so
on Traditional text it turns 游標 into 遊標 and 干擾 into 幹擾. So a character is only rewritten
where the text around it shows Simplified writing:

* A character the converter changes and Taiwan does not use often (it is not among the frequent
  characters of Big5) shows Simplified writing, and is always converted. A character GB2312
  cannot write and `t2s` changes shows Traditional writing.
* A character `t2s` changes is a Traditional form already and stays.
* Any other character the converter would change follows the nearest of those two signs in its
  clause, or in the whole text when its clause has none. A tie goes to Simplified.

Text with no sign of Simplified writing is returned as it came, so converting twice is converting
once.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from enum import Enum
from functools import cache
from itertools import accumulate, pairwise
from typing import Protocol


class _Converter(Protocol):
    def convert(self, input_text: str) -> str: ...


class _Script(Enum):
    SIMPLIFIED = "simplified"
    TRADITIONAL = "traditional"


@cache
def _converter(config: str) -> _Converter:
    """Made on first use: loading the dictionaries takes a moment no other talk should pay."""
    from opencc_purepy import OpenCC

    return OpenCC(config)


# Big5 gives its lowest codes to the characters Taiwan uses often. The rarer ones after them
# include forms only Simplified writing uses often (机, 体, 气).
_LAST_FREQUENT_BIG5 = 0xC67E


def _encoded(charset: str, char: str) -> bytes | None:
    try:
        return char.encode(charset)
    except UnicodeEncodeError:
        return None


@cache
def _is_traditional_form(char: str) -> bool:
    return _converter("t2s").convert(char) != char


@cache
def _shows(char: str) -> _Script | None:
    """The writing a character is a sign of, if it can only come from one of the two."""
    big5 = _encoded("cp950", char)
    frequent = big5 is not None and int.from_bytes(big5) <= _LAST_FREQUENT_BIG5
    simplified = not frequent and _converter("s2t").convert(char) != char
    traditional_ = _encoded("gb2312", char) is None and _is_traditional_form(char)
    if simplified == traditional_:
        return None
    return _Script.SIMPLIFIED if simplified else _Script.TRADITIONAL


_CLAUSE_END = re.compile(r"[，。！？；：、…,.!?;:\n「」『』（）()《》“”\"]")

# Surnames written the same in both scripts that the converter takes for another character (范 for
# 範, 余 for 餘, 涂 for 塗, 于 for 於, 游 for 遊, 朴 for 樸, 郁 for 鬱). A title behind one, or 姓
# before it, says a person is meant, unless the character before makes a word. Each value lists
# the characters that make a word with its surname. After 姓 a surname is kept too, except where 姓
# ends a noun (百姓, 大姓, 小姓, 异姓, 万姓, 百家姓), for the character after it then starts a word
# (老百姓游行).
_BEFORE_WORD = {
    "范": "模示规規典防师師风風就",
    "余": "多其剩业業之有无無课課节節残殘空盈宽寬",
    "涂": "糊",
    "于": "关對对關由属屬等至终終位用基源鉴鑑处處在过過便出善乐樂低高大小优優利助免忙勇敢易难難限"
    "忠敏疏疲精趋趨始止归歸介迫苦长長擅致献獻",
    "游": "旅导導漫周出巡畅暢神遨嬉春夏秋冬郊同重云雲梦夢夜远遠",
    "朴": "淳质質俭儉简簡纯純古醇敦憨",
    "郁": "忧憂抑苍蒼馥浓濃葱蔥芬沉阴陰",
}
_NOUN_ENDING_IN_XING = "百大小异異万萬"
_TITLE = "(?=先生|小姐|女士|太太|老师|老師|教授|博士|医生|醫生|同学|同學)"
_SURNAME = re.compile(
    "|".join(f"(?<![{before}]){surname}{_TITLE}" for surname, before in _BEFORE_WORD.items())
    + f"|(?<![{_NOUN_ENDING_IN_XING}]姓)(?<!百家姓)(?<=姓)[{''.join(_BEFORE_WORD)}]"
)


def _surnames(whole: str) -> set[int]:
    return {found.start() for found in _SURNAME.finditer(whole)}


def _as_simplified(whole: str) -> str:
    """`whole` read as Simplified writing throughout. Traditional characters in it are turned into
    Simplified first, so that the converter's table of words finds a word written in both."""
    converted = _converter("s2tw").convert(_converter("t2s").convert(whole))
    surnames = _surnames(whole)
    # `s2tw` writes 臺 for 台, where Taiwan mostly writes 台.
    return "".join(
        before if at in surnames or (before == "台" and after == "臺") else after
        for at, (before, after) in enumerate(zip(whole, converted, strict=True))
    )


def _nearest(
    at: int, signs: Sequence[int], shown: Sequence[_Script], start: int, stop: int
) -> _Script | None:
    """The sign closest to `at` among those between `start` and `stop`. A tie goes to
    Simplified."""
    low, high = bisect_left(signs, start), bisect_left(signs, stop)
    after = bisect_right(signs, at, low, high)
    near = [i for i in (after - 1, after) if low <= i < high]
    if not near:
        return None
    best = min(near, key=lambda i: (abs(signs[i] - at), shown[i] is not _Script.SIMPLIFIED))
    return shown[best]


def _rewrite(whole: str) -> str:
    names = _surnames(whole)
    found = [
        (at, script)
        for at, char in enumerate(whole)
        if at not in names and (script := _shows(char))
    ]
    signs = [at for at, _ in found]
    shown = [script for _, script in found]
    if _Script.SIMPLIFIED not in shown:
        return whole
    ends = [match.start() for match in _CLAUSE_END.finditer(whole)]

    def written(at: int, char: str, converted: str) -> str:
        if char == converted or _shows(char) is _Script.SIMPLIFIED:
            return converted
        if _is_traditional_form(char):
            return char
        clause = bisect_left(ends, at)
        start = ends[clause - 1] + 1 if clause else 0
        stop = ends[clause] if clause < len(ends) else len(whole)
        script = _nearest(at, signs, shown, start, stop) or _nearest(
            at, signs, shown, 0, len(whole)
        )
        return converted if script is _Script.SIMPLIFIED else char

    return "".join(
        written(at, char, converted)
        for at, (char, converted) in enumerate(zip(whole, _as_simplified(whole), strict=True))
    )


def traditional(texts: Sequence[str]) -> list[str]:
    """`texts`, consecutive pieces of one run of speech, in Traditional characters. Each piece
    keeps its length: the dictionaries map a character or a word to one of the same length."""
    converted = _rewrite("".join(texts))
    bounds = accumulate((len(text) for text in texts), initial=0)
    return [converted[start:end] for start, end in pairwise(bounds)]


def simplified(text: str) -> str:
    return _converter("t2s").convert(text)


@cache
def _one_form(char: str) -> str:
    return _converter("t2s").convert(_converter("s2tw").convert(char))


def same_in_both_scripts(text: str) -> str:
    """One spelling for all the ways to write the same characters, of the same length. For
    comparing, not for reading."""
    return "".join(map(_one_form, text))


def as_written(texts: Sequence[str], names: Sequence[str]) -> list[str]:
    """`texts`, consecutive pieces of one run of speech, with each of `names` spelled as in `names`.

    A recogniser that writes Simplified leaves nothing that tells 于文彬 from 於文彬 or 林昇 from
    林升, so `traditional` can only guess. A name is found by its characters whatever script they
    are in. One of two characters that begins with a surname of `_BEFORE_WORD` is left alone behind
    a character that makes a word with it: 于文 is not in 關於文件."""
    spelled = {same_in_both_scripts(name): name for name in names}
    if not spelled:
        return list(texts)

    def pattern(key: str) -> str:
        makes_word = _BEFORE_WORD.get(key[0]) if len(key) == 2 else None
        return (f"(?<![{makes_word}])" if makes_word else "") + re.escape(key)

    whole = "".join(texts)
    longest_first = sorted(spelled, key=len, reverse=True)
    out = list(whole)
    for found in re.finditer("|".join(map(pattern, longest_first)), same_in_both_scripts(whole)):
        out[found.start() : found.end()] = spelled[found.group()]
    bounds = accumulate((len(text) for text in texts), initial=0)
    return ["".join(out[start:end]) for start, end in pairwise(bounds)]
