"""How well the times of a run place its words, given who really spoke when.

    uv run python scripts/m0/asr/timing.py whisper qwen qwen-pause qwen-align

The reference turns stand in for a perfect diarizer, so what is wrong here is the fault of the
recogniser's times alone. Only characters it recognised correctly and that one person spoke alone
are counted: for those the right speaker is certain. A run without word times gets an even spread
over the segment, which is the best an app could do with it.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from align import Piece, align
from common import Heard, Timed, Window, load_heard, load_windows
from normal import normal_from
from score import moment, overlapped, pieces_of


@dataclass(slots=True)
class Tally:
    chars: int = 0
    wrong_by_char: int = 0
    wrong_by_segment: int = 0
    onset_ms: list[float] = field(default_factory=list[float])
    edge_ms: list[float] = field(default_factory=list[float])
    segment_ms: list[float] = field(default_factory=list[float])
    crossing: int = 0


def char_times(segment: Heard) -> list[tuple[int, int]]:
    """When each character of the segment's text was spoken."""
    count = max(len(segment.text), 1)
    length = segment.end_ms - segment.start_ms
    even = [
        (segment.start_ms + length * i // count, segment.start_ms + length * (i + 1) // count)
        for i in range(count)
    ]
    if not segment.words:
        return even
    times: list[tuple[int, int]] = []
    at = 0
    for word in segment.words:
        found = segment.text.find(word.text, at)
        if found < 0:
            continue
        times += [(word.start_ms, word.start_ms)] * (found - at) + _within(word)
        at = found + len(word.text)
    last = times[-1][1] if times else segment.start_ms
    return times + [(last, last)] * (len(segment.text) - at)


def _within(word: Timed) -> list[tuple[int, int]]:
    count, length = len(word.text), word.end_ms - word.start_ms
    return [
        (word.start_ms + length * i // count, word.start_ms + length * (i + 1) // count)
        for i in range(count)
    ]


def speakers_at(window: Window, at: float) -> set[str]:
    """Who speaks at a moment, or whoever is nearest to it in a silence."""
    distances = [(max(s.start_ms - at, at - s.end_ms, 0.0), s.speaker) for s in window.said]
    nearest = min(d for d, _ in distances)
    return {speaker for d, speaker in distances if d == nearest}


def main_speaker(window: Window, segment: Heard) -> str:
    shares: dict[str, int] = {}
    for s in window.said:
        shared = min(s.end_ms, segment.end_ms) - max(s.start_ms, segment.start_ms)
        shares[s.speaker] = shares.get(s.speaker, 0) + max(shared, 0)
    return max(shares, key=lambda name: shares[name])


def add(tally: Tally, window: Window, segments: Sequence[Heard]) -> None:
    text, times, owners = "", list[tuple[int, int]](), list[int]()
    for index, segment in enumerate(segments):
        form, source = normal_from(segment.text)
        spread = char_times(segment)
        text += form
        times += [spread[i] for i in source]
        owners += [index] * len(form)
        tally.segment_ms.append(segment.end_ms - segment.start_ms)
    labels = [main_speaker(window, s) for s in segments]
    pieces = pieces_of(window, lambda raw: normal_from(raw)[0])
    seen: dict[int, set[str]] = {}
    for piece, outcome in zip(pieces, align(pieces, text), strict=True):
        for i, (position, wrong) in enumerate(zip(outcome.matched, outcome.wrong, strict=True)):
            if wrong or overlapped(window, piece, moment(piece, i)):
                continue
            start, end = times[position]
            tally.chars += 1
            seen.setdefault(owners[position], set()).add(piece.speaker)
            tally.wrong_by_char += piece.speaker not in speakers_at(window, (start + end) / 2)
            tally.wrong_by_segment += labels[owners[position]] != piece.speaker
            if i == 0:
                tally.onset_ms.append(start - piece.start_ms)
    tally.crossing += sum(len(people) > 1 for people in seen.values())
    edges = [s.start_ms for s in segments]
    for before, after in zip(pieces, pieces[1:], strict=False):
        if _changes(before, after):
            tally.edge_ms.append(min(abs(e - after.start_ms) for e in edges))


def _changes(before: Piece, after: Piece) -> bool:
    return before.speaker != after.speaker and before.end_ms <= after.start_ms


def spread_of(values: Sequence[float]) -> str:
    cuts = statistics.quantiles(values, n=20)
    return f"{cuts[9] / 1000:.2f} / {cuts[17] / 1000:.2f}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    parser.add_argument("--corpora", nargs="*", default=[])
    options = parser.parse_args()
    print(
        "| input | run | segments | length s p50 / p90 | hold 2+ people | start of a turn to the "
        "nearest segment start, s p50 / p90 | first word against the reference, s p50 / p90 | "
        "bias s | chars | wrong speaker, one label per segment | by the time of each character |"
    )
    print("|" + " --- |" * 11)
    windows = load_windows(options.corpora)
    for corpus_kind in sorted({f"{w.corpus}.{k}" for w in windows for k in w.kinds}):
        corpus, kind = corpus_kind.split(".")
        for name in options.names:
            heard = load_heard(name)
            tally = Tally()
            for window in windows:
                key = f"{window.id}.{kind}"
                if window.corpus == corpus and key in heard:
                    add(tally, window, heard[key])
            if not tally.chars:
                continue
            count = len(tally.segment_ms)
            print(
                f"| {corpus_kind} | {name} | {count} | {spread_of(tally.segment_ms)} | "
                f"{tally.crossing / count:.1%} | {spread_of(tally.edge_ms)} | "
                f"{spread_of([abs(v) for v in tally.onset_ms])} | "
                f"{statistics.median(tally.onset_ms) / 1000:+.2f} | {tally.chars} | "
                f"{tally.wrong_by_segment / tally.chars:.1%} | "
                f"{tally.wrong_by_char / tally.chars:.1%} |"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
