"""Character error rates of a run, split by overlap, with paired intervals. `report.py` prints them.

A reference character is in the overlap part when, at its moment, somebody else is speaking too.
The reference times utterances only, so a character's moment is its even share of its utterance.
Everything every speaker said counts, so a recogniser that writes one of two voices is charged for
the other. Recognised text that matches nothing is charged to the character it follows.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from align import Outcome, Piece, align
from common import Heard, Window, load_windows
from normal import FILLERS, normal

BLOCK_MS = 60_000
DRAWS = 4000


@dataclass(slots=True)
class Count:
    chars: int = 0
    replaced: int = 0
    left_out: int = 0
    added: int = 0

    def __iadd__(self, other: Count) -> Count:
        self.chars += other.chars
        self.replaced += other.replaced
        self.left_out += other.left_out
        self.added += other.added
        return self

    @property
    def errors(self) -> int:
        return self.replaced + self.left_out + self.added


@dataclass(slots=True)
class Block:
    """One minute of one input."""

    window: str
    parts: dict[str, Count] = field(default_factory=dict[str, Count])

    def part(self, name: str) -> Count:
        return self.parts.setdefault(name, Count())


def without_fillers(text: str) -> str:
    return "".join(c for c in normal(text) if c not in FILLERS)


def pieces_of(window: Window, form: Callable[[str], str]) -> list[Piece]:
    pieces = [Piece(s.speaker, s.start_ms, s.end_ms, form(s.text)) for s in window.said]
    return [p for p in pieces if p.text]


def moment(piece: Piece, index: int) -> float:
    return piece.start_ms + (piece.end_ms - piece.start_ms) * (index + 0.5) / len(piece.text)


def overlapped(window: Window, piece: Piece, at: float) -> bool:
    return any(s.speaker != piece.speaker and s.start_ms <= at < s.end_ms for s in window.said)


def tally(window: Window, pieces: Sequence[Piece], outcomes: Sequence[Outcome]) -> list[Block]:
    blocks: dict[int, Block] = {}
    for piece, outcome in zip(pieces, outcomes, strict=True):
        flags = [overlapped(window, piece, moment(piece, i)) for i in range(len(piece.text))]
        block = blocks.setdefault(piece.start_ms // BLOCK_MS, Block(window.id))
        for i, over in enumerate(flags):
            wrong, matched = outcome.wrong[i], outcome.matched[i]
            one = Count(1, wrong and matched >= 0, wrong and matched < 0, outcome.inserted[i])
            block.part("all").__iadd__(one)
            block.part("overlap" if over else "single").__iadd__(one)
            if not any(flags):
                block.part("clean").__iadd__(one)
    return list(blocks.values())


def score(
    heard: dict[str, list[Heard]], inputs: set[str], corpora: Sequence[str]
) -> dict[str, list[Block]]:
    """The blocks of each kind of input, scored with and without fillers."""
    result: dict[str, list[Block]] = {}
    for window in load_windows(corpora):
        for kind in window.kinds:
            if f"{window.id}.{kind}" not in inputs:
                continue
            text = "".join(h.text for h in heard[f"{window.id}.{kind}"])
            for label, form in (("", normal), ("-fillers", without_fillers)):
                pieces = pieces_of(window, form)
                blocks = tally(window, pieces, align(pieces, form(text)))
                result.setdefault(f"{window.corpus}.{kind}{label}", []).extend(blocks)
    return result


def total(blocks: Sequence[Block], part: str) -> Count:
    out = Count()
    for block in blocks:
        out += block.part(part)
    return out


def rate(blocks: Sequence[Block], part: str) -> float:
    count = total(blocks, part)
    return count.errors / max(count.chars, 1)


def paired(
    one: Sequence[Block], two: Sequence[Block], part: str, by_meeting: bool
) -> tuple[float, float, float]:
    """The rate of `one` minus the rate of `two` and its 95% interval, from resampling minutes or
    whole meetings."""
    groups: dict[str, list[tuple[int, int]]] = {}
    for i, (a, b) in enumerate(zip(one, two, strict=True)):
        errors = a.part(part).errors - b.part(part).errors
        groups.setdefault(a.window if by_meeting else str(i), []).append(
            (errors, a.part(part).chars)
        )
    units = [(sum(e for e, _ in g), sum(n for _, n in g)) for g in groups.values()]
    rng = random.Random(1)
    draws: list[float] = []
    for _ in range(DRAWS):
        pick = rng.choices(units, k=len(units))
        draws.append(sum(e for e, _ in pick) / max(sum(n for _, n in pick), 1))
    draws.sort()
    middle = sum(e for e, _ in units) / max(sum(n for _, n in units), 1)
    return middle, draws[DRAWS * 25 // 1000], draws[DRAWS * 975 // 1000]
