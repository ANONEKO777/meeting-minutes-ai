"""The pieces of a wav an engine is given."""

from __future__ import annotations

import threading
import wave
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path

from backend.core.audio import SAMPLE_RATE
from backend.core.model import Span
from backend.core.ports import Cancelled

LONGEST_MS = 28_000
LONGEST_PAUSE_MS = 2_000
_KIND = (1, 2, SAMPLE_RATE, 0, "NONE", "")


def grouped(spans: Sequence[Span]) -> list[Span]:
    """Neighbouring stretches of speech together, because an engine hears a sentence better with
    what was said around it. A long pause is left out."""
    out: list[Span] = []
    for span in spans:
        if (
            out
            and span.start_ms - out[-1].end_ms <= LONGEST_PAUSE_MS
            and span.end_ms - out[-1].start_ms <= LONGEST_MS
        ):
            out[-1] = Span(out[-1].start_ms, span.end_ms)
        else:
            out.append(span)
    return out


def halved(piece: Span, spans: Sequence[Span]) -> list[Span]:
    """The two halves of a piece that `grouped` made of `spans`, cut at the pause next to its
    middle, or in the middle when there is no pause."""
    middle = (piece.start_ms + piece.end_ms) // 2
    pauses = [
        (before.end_ms + after.start_ms) // 2
        for before, after in pairwise(spans)
        if piece.start_ms < before.end_ms and after.start_ms < piece.end_ms
    ]
    at = min(pauses, key=lambda pause: abs(pause - middle), default=middle)
    return [Span(piece.start_ms, at), Span(at, piece.end_ms)]


def cut(wav: Path, spans: Sequence[Span], folder: Path, cancel: threading.Event) -> list[Path]:
    paths: list[Path] = []
    with wave.open(str(wav), "rb") as reader:
        for span in spans:
            if cancel.is_set():
                raise Cancelled
            first = span.start_ms * SAMPLE_RATE // 1000
            reader.setpos(min(first, reader.getnframes()))
            path = folder / f"c{span.start_ms:08d}-{span.end_ms - span.start_ms}.wav"
            with wave.open(str(path), "wb") as writer:
                writer.setparams(_KIND)
                writer.writeframes(reader.readframes(span.end_ms * SAMPLE_RATE // 1000 - first))
            paths.append(path)
    return paths


def join(wavs: Sequence[Path], into: Path) -> None:
    with wave.open(str(into), "wb") as writer:
        writer.setparams(_KIND)
        for wav in wavs:
            with wave.open(str(wav), "rb") as reader:
                writer.writeframes(reader.readframes(reader.getnframes()))
