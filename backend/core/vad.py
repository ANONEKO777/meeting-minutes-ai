"""Where there is speech, by silero-vad through onnxruntime on the CPU.

silero-vad is nearly deaf to a voice far from the microphone. So it also listens to louder copies
of the sound, and the surest answer counts. Noise does not become speech by that: it scores next
to nothing at any level. What does go wrong is a copy so loud that it clips, so a copy does not
count while the sound is loud already. Nobody has to know how loud the recording is, and a cough
or a slammed door changes only the second after it.
"""

from __future__ import annotations

import threading
import wave
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from backend.core.audio import SAMPLE_RATE
from backend.core.model import Span
from backend.core.onnx import open_session
from backend.core.ports import Cancelled

WINDOW_SAMPLES = 512
CONTEXT_SAMPLES = 64
FRAME_MS = WINDOW_SAMPLES * 1000 // SAMPLE_RATE

START_AT = 0.5
STOP_BELOW = 0.35
MIN_SPEECH_MS = 250
PAUSE_MS = 300
PAD_MS = 150
LONGEST_MS = 28_000
"""What an engine takes in one piece."""
_CUT_FROM_MS = 10_000
_READ_WINDOWS = 512
RAISED_DB = (12, 24)
"""How much louder the copies are."""
LOUDEST_DB = -10
"""A copy counts while its loudest frame of the last `_LOUD_FRAMES` is below this."""
_LOUD_FRAMES = 1000 // FRAME_MS
SETTINGS_KEY = (
    f"silero2|{RAISED_DB}|{LOUDEST_DB}|{START_AT}|{STOP_BELOW}|{MIN_SPEECH_MS}|{PAUSE_MS}|{PAD_MS}"
    f"|{LONGEST_MS}"
)

Probs = NDArray[np.float32]
SpeechScore = Callable[[NDArray[np.float32]], float]
"""How likely one frame of `WINDOW_SAMPLES` is speech, 0 to 1. Called once per frame, in order."""


def load(model: Path) -> Any:
    """The network keeps nothing between calls, so tracks can share it."""
    return open_session(model, threads=1, damaged="語音偵測模型損壞，請到設定重新下載。")


def speech_score(network: Any) -> SpeechScore:
    """A score for one track, which remembers what came before on that track."""
    gains = np.array([1.0, *(10 ** (db / 20) for db in RAISED_DB)], dtype=np.float32)[:, None]
    loudest = 10 ** (LOUDEST_DB / 20) / gains[:, 0]
    loudest[0] = np.inf
    state = np.zeros((2, len(gains), 128), dtype=np.float32)
    rate = np.array(SAMPLE_RATE, dtype=np.int64)
    before = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)
    levels: deque[float] = deque(maxlen=_LOUD_FRAMES)

    def score(frame: NDArray[np.float32]) -> float:
        nonlocal state, before
        copies = np.clip(np.concatenate([before, frame]) * gains, -1.0, 1.0)
        out, state = network.run(None, {"input": copies, "state": state, "sr": rate})
        before = frame[-CONTEXT_SAMPLES:]
        levels.append(float(np.sqrt(np.mean(frame**2))))
        return float(out[max(levels) <= loudest, 0].max())

    return score


def speech_spans(probs: Probs, total_ms: int) -> list[Span]:
    """One span for each stretch of speech between pauses, padded a little. A stretch longer than
    an engine takes is cut at its quietest frame. Spans never overlap."""
    runs: list[tuple[int, int]] = []
    begin: int | None = None
    for frame, p in enumerate([*probs.tolist(), 0.0]):
        if begin is None and p >= START_AT:
            begin = frame
        elif begin is not None and p < STOP_BELOW:
            start, end = begin * FRAME_MS, min(total_ms, frame * FRAME_MS)
            if runs and start - runs[-1][1] < PAUSE_MS:
                start = runs.pop()[0]
            runs.append((start, end))
            begin = None
    spans: list[Span] = []
    for start, end in runs:
        if end - start < MIN_SPEECH_MS:
            continue
        start = max(spans[-1].end_ms if spans else 0, start - PAD_MS)
        end = min(total_ms, end + PAD_MS)
        while end - start > LONGEST_MS:
            first = (start + _CUT_FROM_MS) // FRAME_MS
            last = (start + LONGEST_MS) // FRAME_MS
            cut = (first + int(np.argmin(probs[first:last]))) * FRAME_MS
            spans.append(Span(start, cut))
            start = cut
        spans.append(Span(start, end))
    return spans


@dataclass(frozen=True, slots=True)
class SileroVad:
    model: Path

    def speech(
        self, wav: Path, *, progress: Callable[[float], None], cancel: threading.Event
    ) -> list[Span]:
        score = speech_score(load(self.model))
        probs: list[float] = []
        with wave.open(str(wav), "rb") as reader:
            total = reader.getnframes()
            while raw := reader.readframes(WINDOW_SAMPLES * _READ_WINDOWS):
                if cancel.is_set():
                    raise Cancelled
                samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                windows = -(-len(samples) // WINDOW_SAMPLES)
                padded = np.zeros(windows * WINDOW_SAMPLES, dtype=np.float32)
                padded[: len(samples)] = samples
                probs += [score(window) for window in padded.reshape(-1, WINDOW_SAMPLES)]
                progress(min(1.0, len(probs) * WINDOW_SAMPLES / max(1, total)))
        return speech_spans(np.array(probs, dtype=np.float32), total * 1000 // SAMPLE_RATE)
