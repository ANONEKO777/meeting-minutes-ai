"""Where the audio is cut before recognition. Taken from `backend/core/vad.py` of
speech-subtitle-ai (AGPL-3.0-or-later): silero-vad, then one of two plans.

`long` packs speech into chunks of 20 to 30 s, cut inside silences: the most context per call.
`pause` makes one chunk per stretch of speech between pauses of 300 ms: the chunk edges are then
times an engine without word times can be placed by.
`whole` cuts at the quietest moment of every 20 to 30 s and drops nothing, which shows how much of
an error rate is speech the VAD missed.
"""

from __future__ import annotations

import importlib
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
from common import ENGINES, SAMPLE_RATE, read_wav
from numpy.typing import NDArray

Chunk = tuple[int, int]
WINDOW, CONTEXT = 512, 64
FRAME_MS = WINDOW * 1000 // SAMPLE_RATE
ENTER, LEAVE, MIN_SPEECH_MS, PAD_MS = 0.5, 0.35, 250, 150
LONG_MIN_MS, LONG_MAX_MS, LONG_OVERLAP_MS, LONG_SILENCE_MS = 20_000, 30_000, 500, 3000
PAUSE_MS, PAUSE_MIN_MS, PAUSE_MAX_MS, PAUSE_CUT_FROM_MS = 300, 800, 28_000, 10_000


@cache
def _session() -> Any:
    ort: Any = importlib.import_module("onnxruntime")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    model = ENGINES / "models" / "silero-vad-onnx-v6.2.3" / "silero_vad.onnx"
    return ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])


def speech_probs(wav: Path) -> NDArray[np.float32]:
    samples = read_wav(wav).astype(np.float32) / 32768
    count = -(-len(samples) // WINDOW)
    padded = np.zeros(CONTEXT + count * WINDOW, dtype=np.float32)
    padded[CONTEXT : CONTEXT + len(samples)] = samples
    state = np.zeros((2, 1, 128), dtype=np.float32)
    rate = np.array(SAMPLE_RATE, dtype=np.int64)
    probs = np.zeros(count, dtype=np.float32)
    for i in range(count):
        window = padded[i * WINDOW : (i + 1) * WINDOW + CONTEXT][None, :]
        out, state = _session().run(None, {"input": window, "state": state, "sr": rate})
        probs[i] = out[0, 0]
    return probs


def speech_runs(probs: NDArray[np.float32], min_silence_ms: int) -> list[Chunk]:
    runs: list[Chunk] = []
    begin: int | None = None
    for i, p in enumerate([*probs.tolist(), 0.0]):
        if begin is None:
            begin = i if p >= ENTER else None
        elif p < LEAVE:
            if runs and begin * FRAME_MS - runs[-1][1] < min_silence_ms:
                runs[-1] = (runs[-1][0], i * FRAME_MS)
            else:
                runs.append((begin * FRAME_MS, i * FRAME_MS))
            begin = None
    return [(s, e) for s, e in runs if e - s >= MIN_SPEECH_MS]


def _quietest(probs: NDArray[np.float32], from_ms: int, to_ms: int) -> int:
    first = from_ms // FRAME_MS
    return (first + int(np.argmin(probs[first : to_ms // FRAME_MS + 1]))) * FRAME_MS


def pause_chunks(probs: NDArray[np.float32], total_ms: int) -> list[Chunk]:
    out: list[Chunk] = []
    for begin, end in speech_runs(probs, PAUSE_MS):
        start, stop = max(0, begin - PAD_MS), min(total_ms, end + PAD_MS)
        while stop - start > PAUSE_MAX_MS:
            cut = _quietest(probs, start + PAUSE_CUT_FROM_MS, start + PAUSE_MAX_MS)
            out.append((start, cut))
            start = cut
        if stop - start >= PAUSE_MIN_MS:
            out.append((start, stop))
    return out


def long_chunks(probs: NDArray[np.float32], total_ms: int) -> list[Chunk]:
    """Greedy: the widest silence between 20 and 30 s ends a chunk, a silence of 3 s always does,
    and with no silence there the chunks share 500 ms around the quietest frame."""
    runs = speech_runs(probs, 200)
    out: list[Chunk] = []
    i = 0
    start = max(0, runs[0][0] - PAD_MS) if runs else 0
    while i < len(runs):
        best: tuple[int, int] | None = None
        j = i
        while True:
            end = runs[j][1]
            if end - start > LONG_MAX_MS:
                break
            gap = runs[j + 1][0] - end if j + 1 < len(runs) else LONG_SILENCE_MS
            if gap >= LONG_SILENCE_MS:
                best = (gap, j)
                break
            if end - start >= LONG_MIN_MS and (best is None or gap >= best[0]):
                best = (gap, j)
            j += 1
        if best is None:
            half = LONG_OVERLAP_MS // 2
            cut = _quietest(probs, start + LONG_MIN_MS, start + LONG_MAX_MS - half)
            out.append((start, cut + half))
            start = cut - half
            while i < len(runs) and runs[i][1] <= cut:
                i += 1
            if i < len(runs):
                start = max(start, runs[i][0] - PAD_MS)
            continue
        j = best[1]
        after = runs[j + 1][0] if j + 1 < len(runs) else total_ms
        pad = min(PAD_MS, (after - runs[j][1]) // 2)
        out.append((start, min(total_ms, runs[j][1] + pad)))
        i = j + 1
        if i < len(runs):
            start = runs[i][0] - pad
    return out


def whole_chunks(probs: NDArray[np.float32], total_ms: int) -> list[Chunk]:
    out: list[Chunk] = []
    start = 0
    while total_ms - start > LONG_MAX_MS:
        cut = _quietest(probs, start + LONG_MIN_MS, start + LONG_MAX_MS)
        out.append((start, cut))
        start = cut
    return [*out, (start, total_ms)]


PLANS = {"long": long_chunks, "pause": pause_chunks, "whole": whole_chunks}
