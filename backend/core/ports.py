"""The three model-backed parts of a run. `docs/SPEC.md` section 4 is the contract.

An implementation reports `progress` from 0 to 1. When `cancel` is set it stops its child process
and raises `Cancelled`. A failure a person can act on is an `AppError`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from backend.core.model import AsrSegment, Minutes, Span, SpeakerTurn, Track, Transcript


class Cancelled(Exception):
    """The person stopped the run. Not a failure."""


class Recognizer(Protocol):
    def transcribe(
        self,
        wav: Path,
        spans: Sequence[Span],
        track: Track,
        *,
        terms: Sequence[str],
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[AsrSegment]: ...


class Diarizer(Protocol):
    def diarize(
        self,
        wav: Path,
        spans: Sequence[Span],
        *,
        speaker_count: int | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[SpeakerTurn]: ...


class MinutesWriter(Protocol):
    def write(
        self,
        transcript: Transcript,
        *,
        keep: Minutes | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> Minutes: ...
