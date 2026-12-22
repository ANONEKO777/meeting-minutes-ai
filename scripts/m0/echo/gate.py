"""A way that was tried and not kept: silence the blocks of the microphone that hold only what the
subtraction left of the computer's sound. `measure.py` and `recognise.py` compare it."""

from __future__ import annotations

from collections import deque

import numpy as np
from cases import Audio
from numpy.typing import NDArray

from backend.core.echo import BLOCK

BANDS = np.array([12, 15, 18, 21, 26, 31, 38, 46, 55, 67, 81, 98, 119, 144, 175, 211, 256])
"""190 Hz to 4 kHz."""
AROUND = 3
LEAK_SHARE = 0.3
NOISE_SHARE = 0.1
STEP = 0.01
USER_FROM = 0.2
AUDIBLE = 1.0
MIN_USER = 3
PAD = 9
ECHO_BEFORE = 3
ECHO_AFTER = 12
TINY = 1e-6

USER, ECHO, NEITHER = "u", "e", "-"
"""What a block holds, as letters, so that a run of blocks is a text that can be searched."""


class Listener:
    """Tells whose sound is left in a block. The answer is about the block `AROUND + 1` before the
    last one it was given.

    What the subtraction leaves of an echo is a share of that echo which stays about the same in
    each band of tones, so it learns that share and takes what is louder for the user."""

    def __init__(self) -> None:
        bands = len(BANDS) - 1
        self._window = np.hanning(2 * BLOCK)
        self._before = np.zeros((2, BLOCK))
        self._recent: deque[NDArray[np.float64]] = deque(maxlen=2 * AROUND + 1)
        self._noise = np.full(bands, 3.0)
        self._leak = np.zeros(bands)

    def hear(self, rest: Audio, echo: Audio) -> str:
        now = np.stack([rest, echo])
        spectra = np.fft.rfft(np.concatenate([self._before, now], axis=1) * self._window)
        self._before = now
        power = np.abs(spectra[:, : BANDS[-1]]) ** 2
        self._recent.append(np.add.reduceat(power, BANDS[:-1], axis=1))
        heard, expected = np.mean(self._recent, axis=0)
        self._noise += STEP * (NOISE_SHARE - (np.log10(heard + TINY) < self._noise))
        noise = 10**self._noise
        if expected.sum() < AUDIBLE * noise.sum():
            return NEITHER
        ratio = np.log10((heard + noise) / (expected + noise / 10))
        self._leak += STEP * (LEAK_SHARE - (ratio < self._leak))
        # What is left louder than the echo itself is not an echo.
        self._leak = np.minimum(self._leak, 0)
        usual = 10**self._leak * expected + 2 * noise
        return USER if np.log10((heard + noise) / usual).mean() > USER_FROM else ECHO


def audible(mic: NDArray[np.int16], rest: NDArray[np.int16]) -> NDArray[np.bool_]:
    """For each sample, whether the user speaks near it or no echo is near. `rest` is what the
    subtraction left of `mic`."""
    listener = Listener()
    count = len(mic) // BLOCK
    left = rest[: count * BLOCK].reshape(count, BLOCK).astype(np.float32) / 32768
    echo = mic[: count * BLOCK].reshape(count, BLOCK).astype(np.float32) / 32768 - left
    letters = "".join(map(listener.hear, left, echo))[AROUND + 1 :]
    keep = np.ones(len(mic), np.bool_)
    for block in range(count):
        near_user = letters[max(0, block - PAD - MIN_USER + 1) : block + PAD + MIN_USER]
        near_echo = letters[max(0, block - ECHO_AFTER) : block + ECHO_BEFORE + 1]
        if USER * MIN_USER not in near_user and ECHO in near_echo:
            keep[block * BLOCK : (block + 1) * BLOCK] = False
    return keep
