"""sherpa-onnx's diarization pipeline in pieces, so one costly pass serves every threshold.

The steps and constants follow `offline-speaker-diarization-pyannote-impl.h` of sherpa-onnx 2.0.4
(Apache-2.0): pyannote-segmentation-3.0 over 10 s windows, one voice embedding for each local
speaker of each window, complete-linkage clustering, then a vote for each frame.
`check_clustering.py` compares it with the official pipeline.
"""

# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sherpa_onnx
from common import MODELS, SAMPLE_RATE, Audio, Turn, merged
from numpy.typing import NDArray
from ort_model import open_model

SEGMENTATION = MODELS / "seg" / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMBEDDINGS = {
    "campplus-zh": "3dspeaker_speech_campplus_sv_zh-cn_16k-common",
    "campplus-zh-en": "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced",
    "eres2netv2": "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common",
    "eres2net-base": "3dspeaker_speech_eres2net_base_200k_sv_zh-cn_16k-common",
    "eres2net-large": "3dspeaker_speech_eres2net_large_sv_zh-cn_3dspeaker_16k",
    "wespeaker-zh": "wespeaker_zh_cnceleb_resnet34_LM",
}
WINDOW = 160_000
FRAME = 270
FRAME_OFFSET_MS = 0.5 * 991 / 16
POWERSET = np.array(
    [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [1, 0, 1], [0, 1, 1]], dtype=np.uint8
)


def embedding_path(name: str) -> Path:
    return MODELS / "emb" / f"{EMBEDDINGS[name]}.onnx"


@dataclass(frozen=True, slots=True)
class Local:
    """Who speaks in each window, with speakers numbered inside that window only."""

    labels: NDArray[np.uint8]
    """(windows, frames, 3)"""
    shift: int
    samples: int


@dataclass(frozen=True, slots=True)
class Voices:
    pairs: NDArray[np.int64]
    """(n, 2): window and local speaker of each embedding."""
    clean: NDArray[np.int64]
    """Samples of speech without overlap behind each embedding."""
    vectors: NDArray[np.float32]


def segment(audio: Audio, *, shift: int = SAMPLE_RATE, threads: int = 4, batch: int = 16) -> Local:
    session = open_model(SEGMENTATION, threads)
    count = max(0, -(-(len(audio) - WINDOW) // shift)) + 1
    padded = np.pad(audio, (0, (count - 1) * shift + WINDOW - len(audio)))
    parts: list[NDArray[np.uint8]] = []
    for first in range(0, count, batch):
        windows = [padded[i * shift :][:WINDOW] for i in range(first, min(first + batch, count))]
        scores = session({"x": np.stack(windows)[:, None]})[0]
        parts.append(POWERSET[scores.argmax(-1)])
    return Local(np.concatenate(parts), shift, len(audio))


def embed(audio: Audio, local: Local, name: str, *, threads: int = 4) -> Voices:
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(embedding_path(name)), num_threads=threads
        )
    )
    pairs: list[tuple[int, int]] = []
    clean: list[int] = []
    vectors: list[NDArray[np.float32]] = []
    alone = local.labels * (local.labels.sum(-1, keepdims=True) < 2)
    frames = alone.shape[1]
    for window, speaker in np.argwhere(alone.sum(1) >= 10):
        edges = np.flatnonzero(np.diff(np.pad(alone[window, :, speaker].astype(np.int8), 1)))
        offset = int(window) * local.shift
        spans = [
            (offset + int(a * WINDOW / frames), offset + int(min(b, frames - 1) * WINDOW / frames))
            for a, b in edges.reshape(-1, 2)
        ]
        pieces = [audio[a:b] for a, b in spans if min(b, local.samples) > a]
        stream = extractor.create_stream()
        for piece in pieces:
            stream.accept_waveform(SAMPLE_RATE, piece)
        stream.input_finished()
        if not extractor.is_ready(stream):
            continue
        vector = np.array(extractor.compute(stream), dtype=np.float32)
        if np.isfinite(vector).all():
            pairs.append((int(window), int(speaker)))
            clean.append(sum(map(len, pieces)))
            vectors.append(np.asarray(vector / np.linalg.norm(vector), dtype=np.float32))
    return Voices(np.array(pairs), np.array(clean), np.array(vectors))


def _cluster(voices: Voices, threshold: float, speaker_count: int | None) -> NDArray[np.int64]:
    """Cluster the voices with 2 s of clean speech, then give the others the nearest cluster."""
    keep = voices.clean >= 0.2 * WINDOW
    if keep.sum() <= max(2, speaker_count or 0):
        keep[:] = True
    config = sherpa_onnx.FastClusteringConfig(num_clusters=speaker_count or -1, threshold=threshold)
    kept = np.array(sherpa_onnx.FastClustering(config)(voices.vectors[keep].copy()))
    centers = np.stack([voices.vectors[keep][kept == c].sum(0) for c in range(kept.max() + 1)])
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    labels = (voices.vectors @ centers.T).argmax(1)
    labels[keep] = kept
    return labels


def diarize(
    local: Local,
    voices: Voices,
    *,
    threshold: float = 0.5,
    speaker_count: int | None = None,
    min_on: int = 300,
    min_off: int = 500,
) -> list[Turn]:
    clusters = _cluster(voices, threshold, speaker_count)
    windows, frames, _ = local.labels.shape
    total = (WINDOW + (windows - 1) * local.shift) // FRAME + 1
    votes = np.zeros((total, clusters.max() + 1), dtype=np.int32)
    speaking = np.zeros(total, dtype=np.float32)
    seen = np.zeros(total, dtype=np.float32)
    starts = np.floor(np.arange(windows) * local.shift / FRAME + 0.5).astype(int)
    for window, start in enumerate(starts):
        speaking[start : start + frames] += local.labels[window].sum(1)
        seen[start : start + frames] += 1
    relabelled: dict[int, NDArray[np.int32]] = {}
    for (window, speaker), cluster in zip(voices.pairs, clusters, strict=True):
        grid = relabelled.setdefault(window, np.zeros((frames, votes.shape[1]), dtype=np.int32))
        grid[:, cluster] |= local.labels[window, :, speaker]
    for window, grid in relabelled.items():
        votes[starts[window] : starts[window] + frames] += grid
    count = (speaking / np.maximum(seen, 1e-12) + 0.5).astype(int)
    rank = np.argsort(np.argsort(-votes, axis=1, kind="stable"), axis=1, kind="stable")
    active = (rank < count[:, None]) & (np.arange(total)[:, None] <= local.samples // FRAME)

    turns: list[Turn] = []
    for cluster in range(active.shape[1]):
        edges = np.flatnonzero(np.diff(np.pad(active[:, cluster].astype(np.int8), 1)))
        spans = (edges * FRAME / 16 + FRAME_OFFSET_MS).round().astype(int).reshape(-1, 2)
        row = [Turn(int(a), int(b) + min_off, f"C{cluster}") for a, b in spans]
        joined = (Turn(t.start, t.end - min_off, t.speaker) for t in merged(row))
        turns += [t for t in joined if t.end - t.start > min_on]
    return sorted(turns, key=lambda t: t.start)
