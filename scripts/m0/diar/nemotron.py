"""NVIDIA Nemotron-3-Diarization through onnxruntime alone, in the 30.4 s full-recording profile.

The ONNX file holds the feature extraction and the network. What is left is the speaker cache that
carries voices from one 27.2 s chunk to the next. It is ported from sherpa-onnx's
`nemotron-diarization.cc` (Apache-2.0, Copyright 2026 Xiaomi Corporation and Pingfeng Luo), whose
releases up to 2.0.4 do not contain it yet.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
from common import MODELS, Pcm, Turn, as_float, merged
from numpy.typing import NDArray
from ort_model import open_model

MODEL = (
    MODELS
    / "nemotron"
    / "sherpa-onnx-nemotron-3-diarization-int8-2026-12-21"
    / "nemotron-3-diarization.int8.onnx"
)
SPEAKERS = 8
HIDDEN = 512
FACTOR = 8
HOP = 160
FFT = 512
HISTORY = 2 * HOP
CHUNK = 340
LOOKAHEAD = 40
CACHE = 264
FIFO = 40
UPDATE = 300
WINDOW_FRAMES = (CHUNK + LOOKAHEAD) * FACTOR
WINDOW_SAMPLES = (WINDOW_FRAMES - 1) * HOP + 200

Floats = NDArray[np.float32]
Session = Callable[[Floats, int, Floats], tuple[Floats, Floats, Floats]]


def open_session(model: Path = MODEL, threads: int = 4) -> Session:
    session = open_model(model, threads)

    def run(window: Floats, valid: int, context: Floats) -> tuple[Floats, Floats, Floats]:
        logits, embeds, silence = session(
            {
                "frontend/preemphasized": window[None],
                "chunk_mel_length": np.array(valid, dtype=np.int64),
                "context_embeds": context[None],
                "context_length": np.array(len(context), dtype=np.int64),
            }
        )
        return logits[0], embeds[0], silence

    return run


def _sigmoid(logits: Floats) -> Floats:
    return np.asarray(1 / (1 + np.exp(-np.clip(logits, -60, 60))), dtype=np.float32)


def select_frames(probs: Floats) -> NDArray[np.int64]:
    """The `CACHE` frames that describe the speakers best, grouped by speaker.

    A value equal to `len(probs)` stands for silence.
    """
    count = len(probs)
    boost = np.float32(np.log(2.0))
    budget = CACHE // SPEAKERS - 1
    complement = np.log(np.maximum(0.25, 1 - probs))
    with np.errstate(divide="ignore"):
        raw = np.log(probs) - complement + complement.sum(1, keepdims=True) + boost
    scores = np.full((SPEAKERS, count + 1), -np.inf, dtype=np.float32)
    scores[:, :count] = np.where(probs > 0.5, raw, -np.inf).T
    for row in scores:
        frames = row[:count]
        enough = int((frames > 0).sum()) >= budget // 2
        dropped = (frames <= 0) & enough
        frames[CACHE:] += np.float32(0.05)
        frames[dropped] = -np.inf
        order = np.argsort(-frames, kind="stable")[: budget * 3 // 2]
        frames[order] += boost
        frames[order[: budget * 3 // 4]] += 2 * boost
        row[count] = np.inf
    flat = scores.ravel()
    order = np.argsort(-flat, kind="stable")[:CACHE]
    silent = len(flat)
    picked = np.full(CACHE, silent, dtype=np.int64)
    picked[: len(order)] = np.where(np.isneginf(flat[order]), silent, order)
    picked.sort()
    return np.where(picked == silent, count, picked % (count + 1))


class SpeakerCache:
    def __init__(self) -> None:
        self.context: Floats = np.zeros((0, HIDDEN), dtype=np.float32)
        self._cached = 0
        self._saved: Floats = np.zeros((0, SPEAKERS), dtype=np.float32)

    def update(self, logits: Floats, embeds: Floats, silence: Floats) -> None:
        end = len(self.context) + CHUNK
        fifo = end - self._cached
        if fifo <= FIFO:
            self.context = np.concatenate([self.context, embeds[len(self.context) : end]])
            return
        candidates = self._cached + min(fifo, max(UPDATE, fifo - FIFO))
        if candidates <= CACHE:
            self.context = embeds[:end].copy()
            self._cached = candidates
            return
        known = len(self._saved)
        fresh = _sigmoid(logits[known * FACTOR : candidates * FACTOR])
        fresh = fresh.reshape(-1, FACTOR, SPEAKERS).mean(1)
        probs = np.concatenate([self._saved, fresh])
        chosen = select_frames(probs)
        self._saved = np.concatenate([probs, np.zeros((1, SPEAKERS), np.float32)])[chosen]
        source = np.concatenate([embeds[:candidates], silence[None]])
        self.context = np.concatenate([source[chosen], embeds[candidates:end]])
        self._cached = CACHE


def speaker_probabilities(
    audio: Pcm, run: Session, progress: Callable[[float], None] | None = None
) -> Floats:
    """One row for each 10 ms and one column for each of eight speaker slots."""
    cache = SpeakerCache()
    rows: list[Floats] = []
    offset = 0
    while len(audio) - offset >= HOP:
        available = min(len(audio) - offset, WINDOW_SAMPLES)
        valid = available // HOP
        frames = min(WINDOW_FRAMES, valid + 1)
        commit = min(CHUNK * FACTOR, valid)
        start = offset - FFT // 2
        size = (frames - 1) * HOP + FFT
        stop = min(offset + available, start + size)
        first = max(0, start)
        samples = as_float(audio[max(0, first - 1) : stop])
        previous = samples[:-1]
        if first == 0:
            previous = np.concatenate([np.zeros(1, dtype=np.float32), previous])
        window = np.zeros(size, dtype=np.float32)
        window[first - start : stop - start] = (
            samples[-(stop - first) :] - np.float32(0.97) * previous
        )
        logits, embeds, silence = run(window, valid, cache.context)
        current = logits[len(cache.context) * FACTOR :]
        rows.append(_sigmoid(current[:commit]))
        if valid > commit:
            cache.update(logits, embeds, silence)
        offset += commit * HOP
        if progress:
            progress(min(1.0, offset / len(audio)))
    return np.concatenate(rows) if rows else np.zeros((0, SPEAKERS), dtype=np.float32)


def turns_from(
    probs: Floats,
    *,
    speaker_count: int | None = None,
    threshold: float = 0.5,
    min_on: int = 0,
    min_off: int = 0,
    min_total: int = 0,
) -> list[Turn]:
    """Turns from probabilities. Durations are milliseconds.

    With `speaker_count`, only the slots that speak most stay, and what the others said goes to the
    likeliest slot that stays. Slots that speak less than `min_total` are treated the same way.
    """
    active = probs > threshold
    spoken = active.sum(0) * 10
    ranked = np.argsort(-spoken, kind="stable")
    kept = [int(s) for s in ranked[:speaker_count] if spoken[s] > min_total]
    if not kept:
        return []
    orphan = active.any(1) & ~active[:, kept].any(1)
    active[orphan, np.array(kept)[probs[orphan][:, kept].argmax(1)]] = True
    turns: list[Turn] = []
    for slot in kept:
        edges = np.flatnonzero(np.diff(np.pad(active[:, slot].astype(np.int8), 1)))
        row = [
            Turn(int(a) * 10, int(b) * 10 + min_off, f"S{slot}") for a, b in edges.reshape(-1, 2)
        ]
        joined = (Turn(t.start, t.end - min_off, t.speaker) for t in merged(row))
        turns += [t for t in joined if t.end - t.start >= max(min_on, 10)]
    return sorted(turns, key=lambda t: t.start)
