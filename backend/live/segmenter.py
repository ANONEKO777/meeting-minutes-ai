"""Cut one track into stretches of speech while it is still being recorded.

Pure: samples and a speech score go in, stretches come out. It reads no file, clock or model."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.core.vad import WINDOW_SAMPLES, SpeechScore
from backend.live.audio import SAMPLES_PER_MS, Samples

FRAME_SAMPLES = WINDOW_SAMPLES
FRAME_MS = FRAME_SAMPLES // SAMPLES_PER_MS


@dataclass(frozen=True, slots=True)
class Rules:
    speech_from: float = 0.5
    silence_below: float = 0.35
    pad_ms: int = 160
    """Kept before the first and after the last speech, so that no soft start or end is lost."""
    min_speech_ms: int = 250
    """Less than this between two pauses is a cough or a click."""
    pause_ms: int = 480
    """A pause this long ends a sentence. All of it is waiting time for the reader."""
    long_ms: int = 8_000
    short_pause_ms: int = 220
    """The pause that is enough once a stretch is `long_ms` long."""
    max_ms: int = 15_000
    cut_search_ms: int = 4_000
    """With no pause at `max_ms`, the cut is at the quietest frame of the last `cut_search_ms`."""
    partial_every_ms: int = 1_000


@dataclass(frozen=True, slots=True, eq=False)
class Stretch:
    start_ms: int
    """From the start of the file. It names the stretch: a partial and its final share it."""
    end_ms: int
    samples: Samples
    final: bool


@dataclass(slots=True)
class _Open:
    """A stretch that has begun. Frames are numbered from its first one."""

    first_frame: int
    frames: list[Samples]
    scores: list[float]
    speech_frames: int
    last_speech: int
    goes_on: bool
    """It follows a forced cut, so even a short rest is the end of a sentence."""
    shown_at: int = 0
    """How many frames the last partial had."""


class Segmenter:
    def __init__(self, score: SpeechScore, rules: Rules | None = None, *, start_ms: int = 0):
        self._score = score
        self._rules = rules or Rules()
        self._offset_ms = start_ms
        self._rest: Samples = np.zeros((2, 0), dtype=np.int16)
        self._frame = 0
        self._before: list[Samples] = []
        self._open: _Open | None = None

    def feed(self, samples: Samples, played: Samples | None = None) -> list[Stretch]:
        """Take the next samples, any number of them. `played` is what the computer played
        meanwhile, as long as `samples`, for the microphone. Returns finals in order, each with at
        most one partial, for a stretch that is still open."""
        both = np.stack([samples, np.zeros_like(samples) if played is None else played])
        both = np.concatenate([self._rest, both], axis=1)
        whole = both.shape[1] - both.shape[1] % FRAME_SAMPLES
        self._rest = both[:, whole:]
        finals: list[Stretch] = []
        for begin in range(0, whole, FRAME_SAMPLES):
            finals += self._take(both[:, begin : begin + FRAME_SAMPLES])
        return finals + self._partial()

    def flush(self) -> list[Stretch]:
        """The file has ended: whatever is open is final."""
        left = self._rest.shape[1]
        missing = ((0, 0), (0, FRAME_SAMPLES - left))
        finals = self._take(np.pad(self._rest, missing)) if left else []
        self._rest = self._rest[:, :0]
        return finals + self._finish()

    def _take(self, both: Samples) -> list[Stretch]:
        rules = self._rules
        frame, _ = both
        score = self._score(*(both.astype(np.float32) / 32768.0))
        index, self._frame = self._frame, self._frame + 1
        if self._open is None:
            if score < rules.speech_from:
                self._before = [*self._before, frame][-(rules.pad_ms // FRAME_MS) :]
                return []
            frames = [*self._before, frame]
            self._before = []
            self._open = _Open(
                first_frame=index + 1 - len(frames),
                frames=frames,
                scores=[0.0] * (len(frames) - 1) + [score],
                speech_frames=1,
                last_speech=len(frames) - 1,
                goes_on=False,
            )
            return []
        stretch = self._open
        stretch.frames.append(frame)
        stretch.scores.append(score)
        if score >= rules.silence_below:
            stretch.speech_frames += 1
            stretch.last_speech = len(stretch.frames) - 1
        length_ms = len(stretch.frames) * FRAME_MS
        silent_ms = (len(stretch.frames) - 1 - stretch.last_speech) * FRAME_MS
        if silent_ms >= (rules.pause_ms if length_ms < rules.long_ms else rules.short_pause_ms):
            return self._finish()
        return self._cut() if length_ms >= rules.max_ms else []

    def _finish(self) -> list[Stretch]:
        stretch, self._open = self._open, None
        if stretch is None:
            return []
        pad = self._rules.pad_ms // FRAME_MS
        end = stretch.last_speech + 1 + pad
        self._before = stretch.frames[end:][-pad:]
        if not self._is_speech(stretch):
            return []
        return [self._stretch(stretch, end, final=True)]

    def _cut(self) -> list[Stretch]:
        stretch = self._open
        assert stretch is not None
        search = min(self._rules.cut_search_ms // FRAME_MS, len(stretch.frames) - 1)
        first = len(stretch.frames) - search
        at = first + int(np.argmin(stretch.scores[first:]))
        scores = stretch.scores[at:]
        speech = [i for i, score in enumerate(scores) if score >= self._rules.silence_below]
        self._open = _Open(
            first_frame=stretch.first_frame + at,
            frames=stretch.frames[at:],
            scores=scores,
            speech_frames=len(speech),
            last_speech=speech[-1] if speech else 0,
            goes_on=True,
        )
        return [self._stretch(stretch, at, final=True)]

    def _partial(self) -> list[Stretch]:
        stretch = self._open
        every = self._rules.partial_every_ms // FRAME_MS
        if stretch is None or len(stretch.frames) - stretch.shown_at < every:
            return []
        if not self._is_speech(stretch):
            return []
        stretch.shown_at = len(stretch.frames)
        return [self._stretch(stretch, len(stretch.frames), final=False)]

    def _is_speech(self, stretch: _Open) -> bool:
        needed = 1 if stretch.goes_on else self._rules.min_speech_ms / FRAME_MS
        return stretch.speech_frames >= needed

    def _stretch(self, stretch: _Open, end: int, *, final: bool) -> Stretch:
        end = min(end, len(stretch.frames))
        start_ms = self._offset_ms + stretch.first_frame * FRAME_MS
        return Stretch(
            start_ms, start_ms + end * FRAME_MS, np.concatenate(stretch.frames[:end]), final
        )
