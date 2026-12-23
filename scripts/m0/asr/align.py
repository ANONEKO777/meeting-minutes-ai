"""Align one stream of recognised text with a reference in which several people speak.

An engine writes one stream, the reference has one per speaker, and where people overlap there is
no single right order. So the order is free exactly where it is ambiguous: an utterance must come
after every utterance that ended before it began and after every earlier utterance of the same
speaker, and among the orders this allows, the one with the fewest edits counts (the idea of the
MIMO word error rate with one output stream). No utterance is ever split.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

DELETE, MATCH, INSERT = 0, 1, 2
Row = NDArray[np.int32]


@dataclass(frozen=True, slots=True)
class Piece:
    speaker: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(slots=True)
class Outcome:
    """What happened to one piece. `matched[i]` is the position in the recognised text that
    character `i` was aligned with (right or wrong), or -1 when it was left out. `inserted[i]`
    counts the recognised characters that belong to nothing and follow character `i`."""

    matched: list[int]
    wrong: list[bool]
    inserted: list[int]


def _codes(text: str) -> NDArray[np.int32]:
    return np.array([ord(c) for c in text], dtype=np.int32)


def _through(before: Row, piece: NDArray[np.int32], hyp: Row) -> tuple[Row, NDArray[np.uint8]]:
    """The edit distance rows of one piece from the row before it, with the step taken."""
    index = np.arange(len(before), dtype=np.int32)
    steps = np.empty((len(piece), len(before)), dtype=np.uint8)
    row = before
    for i, code in enumerate(piece):
        down = row + 1
        diagonal = np.empty_like(row)
        diagonal[0] = 1 << 29
        diagonal[1:] = row[:-1] + (hyp != code)
        best = np.minimum(down, diagonal)
        after = np.minimum.accumulate(best - index) + index
        steps[i] = np.where(after < best, INSERT, np.where(diagonal <= down, MATCH, DELETE))
        row = after
    return row, steps


def _ready(pieces: Sequence[Piece], done: frozenset[int]) -> list[int]:
    waiting = [i for i in range(len(pieces)) if i not in done]
    return [
        i
        for i in waiting
        if not any(
            j != i
            and (
                pieces[j].end_ms <= pieces[i].start_ms
                or (pieces[j].speaker == pieces[i].speaker and j < i)
            )
            for j in waiting
        )
    ]


def align(pieces: Sequence[Piece], hyp_text: str) -> list[Outcome]:
    """`pieces` in order of start, none of them empty. Returns one outcome per piece. Their edits
    add up to the distance."""
    hyp = _codes(hyp_text)
    codes = [_codes(p.text) for p in pieces]
    outcomes = [
        Outcome([-1] * len(p.text), [True] * len(p.text), [0] * len(p.text)) for p in pieces
    ]
    if not pieces:
        return outcomes
    start: frozenset[int] = frozenset()
    rows: dict[frozenset[int], Row] = {start: np.arange(len(hyp) + 1, dtype=np.int32)}
    came: dict[frozenset[int], list[tuple[int, Row, NDArray[np.uint8]]]] = {}
    layer = {start}
    for _ in pieces:
        following: set[frozenset[int]] = set()
        for state in layer:
            for i in _ready(pieces, state):
                row, steps = _through(rows[state], codes[i], hyp)
                target = state | {i}
                came.setdefault(target, []).append((i, row, steps))
                following.add(target)
        for state in following:
            rows[state] = np.minimum.reduce([row for _, row, _ in came[state]])
        layer = following

    state, j = frozenset(range(len(pieces))), len(hyp)
    last = len(pieces) - 1
    while state:
        i, _, steps = min(came[state], key=lambda c: int(c[1][j]))
        at = len(pieces[i].text) - 1
        while at >= 0:
            step = steps[at, j]
            if step == INSERT:
                outcomes[i].inserted[at] += 1
                j -= 1
            elif step == MATCH:
                j -= 1
                outcomes[i].matched[at] = j
                outcomes[i].wrong[at] = pieces[i].text[at] != hyp_text[j]
                at -= 1
            else:
                at -= 1
        state = state - {i}
        last = i
    outcomes[last].inserted[0] += j
    return outcomes


def distance(outcomes: Sequence[Outcome]) -> int:
    return sum(sum(o.wrong) + sum(o.inserted) for o in outcomes)
