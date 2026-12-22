"""Character error rates of the runs, split by overlap, with paired intervals.

    uv run python scripts/m0/asr/score.py whisper qwen tea --against qwen

A reference character is in the overlap part when, at its moment, somebody else is speaking too.
The reference times utterances only, so a character's moment is its even share of its utterance.
Everything every speaker said counts, so a recogniser that writes one of two voices is charged for
the other. Recognised text that matches nothing is charged to the character it follows.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from align import Outcome, Piece, align
from common import Heard, Window, load_heard, load_windows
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


def paired(one: Sequence[Block], two: Sequence[Block], part: str, by_meeting: bool) -> str:
    """The rate of `one` minus the rate of `two`, resampling minutes or whole meetings."""
    pairs = [
        (a.window, a.part(part).errors, b.part(part).errors, a.part(part).chars)
        for a, b in zip(one, two, strict=True)
    ]
    groups: dict[str, list[tuple[int, int, int]]] = {}
    for i, (window, a, b, n) in enumerate(pairs):
        groups.setdefault(window if by_meeting else str(i), []).append((a, b, n))
    units = [tuple(sum(column) for column in zip(*g, strict=True)) for g in groups.values()]
    rng = random.Random(1)
    draws: list[float] = []
    for _ in range(DRAWS):
        pick = rng.choices(units, k=len(units))
        draws.append(sum(a - b for a, b, _ in pick) / max(sum(n for _, _, n in pick), 1))
    draws.sort()
    middle = sum(a - b for a, b, _ in units) / max(sum(n for _, _, n in units), 1)
    low, high = draws[DRAWS * 25 // 1000], draws[DRAWS * 975 // 1000]
    better = sum(a < b for a, b, _ in units)
    return f"{middle:+.2%} [{low:+.2%}, {high:+.2%}] lower in {better}/{len(units)}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    parser.add_argument("--against")
    parser.add_argument("--corpora", nargs="*", default=[])
    options = parser.parse_args()
    runs = {name: load_heard(name) for name in options.names}
    shared = set[str].intersection(*(set(heard) for heard in runs.values()))
    scores = {name: score(heard, shared, options.corpora) for name, heard in runs.items()}
    inputs = list(next(iter(scores.values())))
    print(f"{len(shared)} inputs that every run has: {' '.join(sorted(shared))}\n")
    print("| input | run | chars | CER | sub | del | ins | single | overlap | clean utterances |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for key in inputs:
        for name, scored in scores.items():
            blocks = scored[key]
            n = total(blocks, "all")
            shares = " | ".join(f"{v / n.chars:.1%}" for v in (n.replaced, n.left_out, n.added))
            parts = " | ".join(f"{rate(blocks, p):.1%}" for p in ("single", "overlap", "clean"))
            print(f"| {key} | {name} | {n.chars} | {n.errors / n.chars:.2%} | {shares} | {parts} |")
        n = {p: total(scores[options.names[0]][key], p).chars for p in ("single", "overlap")}
        print(f"  {key}: overlap holds {n['overlap'] / (n['overlap'] + n['single']):.1%} of it")
    if options.against:
        base = scores[options.against]
        for key in inputs:
            for name, scored in scores.items():
                if name == options.against:
                    continue
                for part in ("all", "single", "overlap"):
                    minutes = paired(scored[key], base[key], part, by_meeting=False)
                    meetings = paired(scored[key], base[key], part, by_meeting=True)
                    print(
                        f"{key} {part}: {name} minus {options.against}: minutes {minutes}; "
                        f"meetings {meetings}"
                    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
