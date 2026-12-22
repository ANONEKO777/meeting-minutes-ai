"""Where there is speech, by silero-vad through onnxruntime on the CPU."""

from __future__ import annotations

import importlib
import os
import threading
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
from numpy.typing import NDArray

from backend.core.audio import SAMPLE_RATE
from backend.core.errors import AppError
from backend.core.model import Span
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
SETTINGS_KEY = f"silero|{START_AT}|{STOP_BELOW}|{MIN_SPEECH_MS}|{PAUSE_MS}|{PAD_MS}|{LONGEST_MS}"

Probs = NDArray[np.float32]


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


def _open_session(model: Path) -> Any:
    """The variable stops the uploader of the builds that have one, the call the Windows event
    tracing. Nothing else in the app may import onnxruntime without both."""
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    ort: Any = importlib.import_module("onnxruntime")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    try:
        return ort.InferenceSession(
            model.read_bytes(), sess_options=options, providers=["CPUExecutionProvider"]
        )
    except Exception as exc:  # onnxruntime has no common error type of its own
        raise AppError("vad_damaged", "語音偵測模型損壞，請重新下載。", status=409) from exc


@dataclass(frozen=True, slots=True)
class SileroVad:
    model: Path

    def speech(
        self, wav: Path, *, progress: Callable[[float], None], cancel: threading.Event
    ) -> list[Span]:
        session = _open_session(self.model)
        state = np.zeros((2, 1, 128), dtype=np.float32)
        rate = np.array(SAMPLE_RATE, dtype=np.int64)
        context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)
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
                buffer = np.concatenate([context, padded])
                for at in range(0, windows * WINDOW_SAMPLES, WINDOW_SAMPLES):
                    window = buffer[at : at + CONTEXT_SAMPLES + WINDOW_SAMPLES][None, :]
                    out, state = cast(
                        "tuple[Probs, Probs]",
                        session.run(None, {"input": window, "state": state, "sr": rate}),
                    )
                    probs.append(float(out[0, 0]))
                context = buffer[-CONTEXT_SAMPLES:]
                progress(min(1.0, len(probs) * WINDOW_SAMPLES / max(1, total)))
        return speech_spans(np.array(probs, dtype=np.float32), total * 1000 // SAMPLE_RATE)
