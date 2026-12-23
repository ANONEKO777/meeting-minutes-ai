"""Made-up audio whose loudness says what it is, so that tests need no model."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from backend.live.audio import SAMPLES_PER_MS, Samples


def speech(ms: int, level: int = 8000) -> Samples:
    return np.full(ms * SAMPLES_PER_MS, level, dtype=np.int16)


def voice(ms: int, level: int, who: int) -> Samples:
    """As loud as `speech`, and unlike the voice of anyone else."""
    signs = np.random.default_rng(who).choice([-1, 1], ms * SAMPLES_PER_MS)
    return (signs * level).astype(np.int16)


def silence(ms: int) -> Samples:
    return np.zeros(ms * SAMPLES_PER_MS, dtype=np.int16)


def loudness(frame: NDArray[np.float32], _played: NDArray[np.float32]) -> float:
    """Speech above a level of 3277, and in between the louder the likelier."""
    return min(1.0, float(np.abs(frame).mean()) * 10)
