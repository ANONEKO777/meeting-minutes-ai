"""Silero VAD, one frame at a time. Copied from the subtitle project's `core/vad.py`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from backend.core.onnx import open_session
from backend.live.audio import SAMPLE_RATE
from backend.live.segmenter import SpeechScore

_CONTEXT_SAMPLES = 64


def load_vad(model: Path) -> Any:
    """The loaded network. It keeps nothing between calls, so both tracks share it."""
    return open_session(model, threads=1, damaged="語音偵測模型損壞，請到設定重新下載。")


def silero(network: Any) -> SpeechScore:
    """A score for one track, with the state of that track."""
    state = np.zeros((2, 1, 128), dtype=np.float32)
    context = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)
    rate = np.array(SAMPLE_RATE, dtype=np.int64)

    def score(frame: NDArray[np.float32]) -> float:
        nonlocal state, context
        window = np.concatenate([context, frame])[None, :]
        out, state = network.run(None, {"input": window, "state": state, "sr": rate})
        context = frame[-_CONTEXT_SAMPLES:]
        return float(out[0, 0])

    return score
