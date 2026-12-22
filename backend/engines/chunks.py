"""The pieces of a wav an engine is given."""

from __future__ import annotations

import threading
import wave
from collections.abc import Sequence
from pathlib import Path

from backend.core.audio import SAMPLE_RATE
from backend.core.model import Span
from backend.core.ports import Cancelled

LONGEST_MS = 28_000
LONGEST_PAUSE_MS = 2_000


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


def cut(wav: Path, spans: Sequence[Span], folder: Path, cancel: threading.Event) -> list[Path]:
    paths: list[Path] = []
    with wave.open(str(wav), "rb") as reader:
        for index, span in enumerate(spans):
            if cancel.is_set():
                raise Cancelled
            first = span.start_ms * SAMPLE_RATE // 1000
            reader.setpos(min(first, reader.getnframes()))
            path = folder / f"c{index:05d}.wav"
            with wave.open(str(path), "wb") as writer:
                writer.setparams((1, 2, SAMPLE_RATE, 0, "NONE", ""))
                writer.writeframes(reader.readframes(span.end_ms * SAMPLE_RATE // 1000 - first))
            paths.append(path)
    return paths
