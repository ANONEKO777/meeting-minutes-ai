"""Who speaks when, by NVIDIA Nemotron-3-Diarization through onnxruntime on the CPU.

The ONNX file holds the feature extraction and the network, which takes 30.4 s at a time. What is
left is the speaker cache that carries the voices from one chunk of 27.2 s to the next. It is
ported from sherpa-onnx's `nemotron-diarization.cc` (Apache-2.0, Copyright 2026 Xiaomi Corporation
and Pingfeng Luo), whose releases up to 2.0.4 do not contain it. `docs/m0/diarization.md` has the
measurements behind the choice and the settings.
"""

from __future__ import annotations

import os
import threading
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from backend.core.model import Span, SpeakerId, SpeakerTurn
from backend.core.onnx import open_session
from backend.core.ports import Cancelled

SPEAKERS = 8
"""The most voices the model tells apart."""
THRESHOLD = 0.5
LEAST_SPOKEN_MS = 5000
"""When nobody said how many people there are, a voice heard for less than this is not one."""
SETTINGS_KEY = f"{THRESHOLD}|{LEAST_SPOKEN_MS}"
FRAME_MS = 10

_HIDDEN = 512
_FACTOR = 8
"""Frames of 10 ms in one frame of the network."""
_HOP = 160
_FFT = 512
_CHUNK = 340
_LOOKAHEAD = 40
_CACHE = 264
_FIFO = 40
_UPDATE = 300
_WINDOW_FRAMES = (_CHUNK + _LOOKAHEAD) * _FACTOR
_WINDOW_SAMPLES = (_WINDOW_FRAMES - 1) * _HOP + 200

Floats = NDArray[np.float32]
Network = Callable[[Floats, int, Floats], tuple[Floats, Floats, Floats]]
"""Samples, how many frames of them are sound, and the cache, to the logits of each frame of 10 ms,
the embedding of each frame of the network, and the embedding of silence."""
Read = Callable[[int, int], Floats]
"""The samples from one position to another."""


@dataclass(frozen=True, slots=True)
class NemotronDiarizer:
    model: Path

    def diarize(
        self,
        wav: Path,
        spans: Sequence[Span],
        *,
        speaker_count: int | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[SpeakerTurn]:
        def step(done: float) -> None:
            if cancel.is_set():
                raise Cancelled
            progress(done)

        network = _open(self.model)
        with wave.open(str(wav), "rb") as reader:

            def read(start: int, stop: int) -> Floats:
                reader.setpos(start)
                raw = np.frombuffer(reader.readframes(stop - start), dtype="<i2")
                return raw.astype(np.float32) / np.float32(32768)

            probs = speaker_probabilities(read, reader.getnframes(), network, step)
        return turns_from(probs, speaker_count)


def _open(model: Path) -> Network:
    session = open_session(
        model,
        threads=min(4, os.cpu_count() or 1),
        damaged="分辨說話者的模型損壞，請到設定重新下載。",
    )

    def run(window: Floats, valid: int, context: Floats) -> tuple[Floats, Floats, Floats]:
        logits, embeds, silence = session.run(
            None,
            {
                "frontend/preemphasized": window[None],
                "chunk_mel_length": np.array(valid, dtype=np.int64),
                "context_embeds": context[None],
                "context_length": np.array(len(context), dtype=np.int64),
            },
        )
        return logits[0], embeds[0], silence

    return run


def _sigmoid(logits: Floats) -> Floats:
    return np.asarray(1 / (1 + np.exp(-np.clip(logits, -60, 60))), dtype=np.float32)


def select_frames(probs: Floats) -> NDArray[np.int64]:
    """The `_CACHE` frames that describe the speakers best, grouped by speaker. A value equal to
    `len(probs)` stands for silence."""
    count = len(probs)
    boost = np.float32(np.log(2.0))
    budget = _CACHE // SPEAKERS - 1
    complement = np.log(np.maximum(0.25, 1 - probs))
    with np.errstate(divide="ignore"):
        raw = np.log(probs) - complement + complement.sum(1, keepdims=True) + boost
    scores = np.full((SPEAKERS, count + 1), -np.inf, dtype=np.float32)
    scores[:, :count] = np.where(probs > 0.5, raw, -np.inf).T
    for row in scores:
        frames = row[:count]
        enough = int((frames > 0).sum()) >= budget // 2
        dropped = (frames <= 0) & enough
        frames[_CACHE:] += np.float32(0.05)
        frames[dropped] = -np.inf
        order = np.argsort(-frames, kind="stable")[: budget * 3 // 2]
        frames[order] += boost
        frames[order[: budget * 3 // 4]] += 2 * boost
        row[count] = np.inf
    flat = scores.ravel()
    order = np.argsort(-flat, kind="stable")[:_CACHE]
    silent = len(flat)
    picked = np.full(_CACHE, silent, dtype=np.int64)
    picked[: len(order)] = np.where(np.isneginf(flat[order]), silent, order)
    picked.sort()
    return np.where(picked == silent, count, picked % (count + 1))


class _SpeakerCache:
    def __init__(self) -> None:
        self.context: Floats = np.zeros((0, _HIDDEN), dtype=np.float32)
        self._cached = 0
        self._saved: Floats = np.zeros((0, SPEAKERS), dtype=np.float32)

    def update(self, logits: Floats, embeds: Floats, silence: Floats) -> None:
        end = len(self.context) + _CHUNK
        fifo = end - self._cached
        if fifo <= _FIFO:
            self.context = np.concatenate([self.context, embeds[len(self.context) : end]])
            return
        candidates = self._cached + min(fifo, max(_UPDATE, fifo - _FIFO))
        if candidates <= _CACHE:
            self.context = embeds[:end].copy()
            self._cached = candidates
            return
        known = len(self._saved)
        fresh = _sigmoid(logits[known * _FACTOR : candidates * _FACTOR])
        fresh = fresh.reshape(-1, _FACTOR, SPEAKERS).mean(1)
        probs = np.concatenate([self._saved, fresh])
        chosen = select_frames(probs)
        self._saved = np.concatenate([probs, np.zeros((1, SPEAKERS), np.float32)])[chosen]
        source = np.concatenate([embeds[:candidates], silence[None]])
        self.context = np.concatenate([source[chosen], embeds[candidates:end]])
        self._cached = _CACHE


def speaker_probabilities(
    read: Read, total: int, network: Network, progress: Callable[[float], None]
) -> Floats:
    """One row for each 10 ms and one column for each voice the model has room for."""
    cache = _SpeakerCache()
    rows: list[Floats] = []
    offset = 0
    while total - offset >= _HOP:
        available = min(total - offset, _WINDOW_SAMPLES)
        valid = available // _HOP
        frames = min(_WINDOW_FRAMES, valid + 1)
        commit = min(_CHUNK * _FACTOR, valid)
        start = offset - _FFT // 2
        size = (frames - 1) * _HOP + _FFT
        stop = min(offset + available, start + size)
        first = max(0, start)
        samples = read(max(0, first - 1), stop)
        previous = samples[:-1]
        if first == 0:
            previous = np.concatenate([np.zeros(1, dtype=np.float32), previous])
        window = np.zeros(size, dtype=np.float32)
        window[first - start : stop - start] = (
            samples[-(stop - first) :] - np.float32(0.97) * previous
        )
        logits, embeds, silence = network(window, valid, cache.context)
        current = logits[len(cache.context) * _FACTOR :]
        rows.append(_sigmoid(current[:commit]))
        if valid > commit:
            cache.update(logits, embeds, silence)
        offset += commit * _HOP
        progress(min(1.0, offset / total))
    return np.concatenate(rows) if rows else np.zeros((0, SPEAKERS), dtype=np.float32)


def turns_from(probs: Floats, speaker_count: int | None) -> list[SpeakerTurn]:
    """The voices that speak most stay: as many as `speaker_count` says, or each that speaks for a
    while. What the others said goes to the likeliest voice that stays."""
    active = probs > THRESHOLD
    spoken_ms = active.sum(0) * FRAME_MS
    ranked = np.argsort(-spoken_ms, kind="stable")
    least_ms = 0 if speaker_count else min(LEAST_SPOKEN_MS, int(spoken_ms.max(initial=0)) - 1)
    kept = [int(slot) for slot in ranked[:speaker_count] if spoken_ms[slot] > least_ms]
    if not kept:
        return []
    orphan = active.any(1) & ~active[:, kept].any(1)
    active[orphan, np.array(kept)[probs[orphan][:, kept].argmax(1)]] = True
    turns = [
        SpeakerTurn(int(begin) * FRAME_MS, int(end) * FRAME_MS, SpeakerId(f"voice{slot}"))
        for slot in kept
        for begin, end in np.flatnonzero(
            np.diff(np.pad(active[:, slot].astype(np.int8), 1))
        ).reshape(-1, 2)
    ]
    return sorted(turns, key=lambda turn: turn.start_ms)
