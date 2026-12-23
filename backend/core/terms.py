"""The names a person keeps: people, projects, products and companies, as that person writes them.

One list for the whole computer, in `terms.json` of the data folder. `tidy` is the only way in, so
everywhere else a name has no comma, is two to forty characters long and stands in the list once.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.core import codec
from backend.core.errors import AppError
from backend.core.files import read_file, write_file
from backend.core.zh_script import same_in_both_scripts, simplified

log = logging.getLogger(__name__)

SHORTEST = 2
LONGEST = 40
MOST = 200
"""Both limits together keep the prompt of the recogniser inside what it has memory for. CrispASR
v0.8.49 sets aside 4,096 positions for the list, up to 28 seconds of sound (about 360) and the
answer (512). It cuts nothing off: a longer prompt takes more graphics memory for the same model,
which itself reads 65,536."""

# The list goes to the program joined with commas. `|` also keeps the marks of the model's own
# prompt, such as `<|im_end|>`, out of a name.
_BETWEEN = re.compile(r"[\r\n\t,，、;；|]+")


@dataclass(frozen=True, slots=True)
class Terms:
    terms: tuple[str, ...] = ()


def tidy(written: Iterable[str]) -> tuple[str, ...]:
    """The names in what a person typed or pasted, in the order they were written. A name written
    twice stays at its first place in its last spelling: whoever adds 鍾小明 under 鐘小明 corrects
    it, and the recogniser cannot tell the two apart. Raises `AppError` when one does not fit."""
    names: dict[str, str] = {}
    for part in (part for text in written for part in _BETWEEN.split(text)):
        # Pasted text brings invisible characters, and a control character ends a command line.
        seen = "".join(c for c in part if c.isspace() or unicodedata.category(c)[0] != "C")
        name = " ".join(unicodedata.normalize("NFC", seen).split())
        if not any(c.isalnum() for c in name):
            continue
        if len(name) < SHORTEST:
            raise AppError("term_too_short", f"「{name}」只有一個字，請寫完整的名稱。", status=422)
        if len(name) > LONGEST:
            raise AppError(
                "term_too_long",
                f"「{name[:12]}…」太長了，一個詞最多 {LONGEST} 個字。"
                "詞和詞之間要換行或用逗號分開。",
                status=422,
            )
        names[same_in_both_scripts(name).casefold()] = name
    if len(names) > MOST:
        raise AppError(
            "too_many_terms",
            f"詞彙表最多 {MOST} 個詞，這裡有 {len(names)} 個。請刪掉少用的詞。",
            status=422,
        )
    return tuple(names.values())


def for_recogniser(names: Iterable[str]) -> tuple[str, ...]:
    """The names the way they help the recogniser most: in Simplified characters (`docs/m0/asr.md`
    section 7). In one fixed order, so that moving a name in the list repeats no recognition."""
    return tuple(sorted({simplified(name) for name in names}))


RECITED = 3


def recited(texts: Sequence[str], told: Sequence[str]) -> list[bool]:
    """Which of `texts`, consecutive pieces of what was heard, are `told` read back. Given a sound
    without speech, Qwen3-ASR answers with its list, from some name on. A long list it leaves
    names out of, and it may stop in the middle of one. So what begins with `RECITED` names in the
    order of the list and holds nothing but names is taken for that. Fewer may be a person who
    calls somebody."""
    names = [_bare(name) for name in told]
    beginnings = tuple("".join(names[at : at + RECITED]) for at in range(len(names) - RECITED + 1))
    longest_first = sorted(names, key=len, reverse=True)
    any_names = re.compile(f"(?:{'|'.join(map(re.escape, longest_first))})*")

    def only_names(said: str) -> bool:
        found = any_names.match(said)
        rest = said[found.end() :] if found else said
        return any(name.startswith(rest) for name in names)

    bare = [_bare(text) for text in texts]
    out = [False] * len(texts)
    for first in range(len(texts)):
        said, stop = "", first
        while stop < len(bare) and only_names(said + bare[stop]):
            said += bare[stop]
            stop += 1
        if said.startswith(beginnings):
            out[first:stop] = [True] * (stop - first)
    return out


def _bare(text: str) -> str:
    return "".join(c for c in same_in_both_scripts(text).casefold() if c.isalnum())


class TermStore:
    """The only reader and writer of `terms.json`."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> tuple[str, ...]:
        """Empty when the file cannot be read, because a meeting is worth more than its names."""
        try:
            return codec.parse(Terms, read_file(self._path)).terms
        except FileNotFoundError:
            return ()
        except (OSError, ValueError) as exc:
            log.warning("the list of names cannot be read: %s", type(exc).__name__)
            return ()

    def replace(self, written: Iterable[str]) -> tuple[str, ...]:
        names = tidy(written)
        write_file(self._path, codec.document(Terms(names)))
        return names
