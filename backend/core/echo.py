"""Takes out of the microphone what the computer itself played.

Someone who listens on loudspeakers has the others on the microphone track too, so their words
would be written twice, once as the user's. `EchoRemover` learns how the computer's sound arrives
at the microphone and subtracts it. It is a partitioned-block frequency-domain Kalman filter
(Enzner and Vary 2006, Kuech 2014), which goes on learning while the user speaks.

What it leaves is quiet enough to be read as silence most of the time. Silencing the rest as well
was tried and cost more of the user's words than it saved: `docs/m0/echo.md`.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

Samples = NDArray[np.int16]
Sound = NDArray[np.float32]
Spectrum = NDArray[np.complex64]

BLOCK = 512
_PARTS = 12
"""The filter reaches this many blocks back, 384 ms: the way through the sound card and the room."""
_KEEPS = 0.999
"""How much of what was learnt is still taken for true one block later."""
_FIRST_DOUBT = 0.1
_LEAST_PATH = 1e-2
_FOLLOW_CLOCK = 0.05
_MOST_TURN = 0.1
"""Samples a block, 200 ppm."""

SETTINGS_KEY = (
    f"echo1|{BLOCK}|{_PARTS}|{_KEEPS}|{_FIRST_DOUBT}|{_LEAST_PATH}|{_FOLLOW_CLOCK}|{_MOST_TURN}"
)
_TINY = 1e-6
_FULL_SCALE = 32768


def _spectrum(sound: Sound) -> Spectrum:
    """Of each row. numpy keeps single precision here and in `_sound`; `asarray` only tells the
    type checker."""
    return np.asarray(np.fft.rfft(sound), np.complex64)


def _sound(spectrum: Spectrum) -> Sound:
    return np.asarray(np.fft.irfft(spectrum), np.float32)


def _loudness(samples: Samples) -> Sound:
    return np.asarray(samples / np.float32(_FULL_SCALE), np.float32)


def _power(spectrum: Spectrum) -> Sound:
    return spectrum.real**2 + spectrum.imag**2


class EchoRemover:
    """For one meeting, whose two tracks come in pieces. It remembers what it learnt."""

    def __init__(self) -> None:
        shape = (_PARTS, BLOCK + 1)
        self._played = np.zeros(shape, np.complex64)
        self._path = np.zeros(shape, np.complex64)
        self._doubt = np.full(shape, _FIRST_DOUBT, np.float32)
        self._missed = np.zeros(BLOCK + 1, np.float32)
        self._before = np.zeros(BLOCK, np.float32)
        self._turn = 0.0
        self._tones = (np.pi * np.arange(BLOCK + 1) / BLOCK).astype(np.float32)

    def remove(self, mic: Samples, system: Samples) -> Samples:
        """`mic` without the computer's sound. Both are the same stretch, in whole `BLOCK`s."""
        out = np.empty_like(mic)
        for at in range(0, len(mic), BLOCK):
            part = slice(at, at + BLOCK)
            heard, played = _loudness(mic[part]), _loudness(system[part])
            rest = heard - self._echo(heard, played)
            # Louder than before, it was not an echo: a headset was plugged in, for example.
            if rest @ rest < heard @ heard:
                out[part] = np.clip(np.rint(rest * _FULL_SCALE), -_FULL_SCALE, _FULL_SCALE - 1)
            else:
                out[part] = mic[part]
        return out

    def _echo(self, heard: Sound, system: Sound) -> Sound:
        """What of `heard` is the computer's sound, by what was learnt before this block."""
        self._played = np.roll(self._played, 1, axis=0)
        self._played[0] = _spectrum(np.concatenate([self._before, system]))
        self._before = system
        if not self._played.any():
            self._path *= self._clock()
            return np.zeros(BLOCK, np.float32)
        echo = _sound((self._played * self._path).sum(axis=0))[BLOCK:]
        self._learn(_spectrum(np.concatenate([np.zeros(BLOCK, np.float32), heard - echo])))
        return echo

    def _learn(self, rest: Spectrum) -> None:
        self._missed = (self._missed + _power(rest)) / 2
        loud = _power(self._played)
        gain = self._doubt / ((self._doubt * loud).sum(axis=0) / 2 + self._missed + _TINY)
        reach = _sound(gain * self._played.conj() * rest)
        reach[:, BLOCK:] = 0
        change = _spectrum(reach)
        self._hear_clock(change)
        self._path = _KEEPS * (self._path + change) * self._clock()
        size = _power(self._path)
        # Without these two, a band that has faded away would never be learnt again, nor a
        # loudspeaker that is switched on in the middle of the meeting.
        size = np.maximum(size, np.maximum(size.mean(axis=1, keepdims=True), _LEAST_PATH))
        kept = _KEEPS**2
        self._doubt = kept * (1 - gain * loud / 2) * self._doubt + (1 - kept) * size

    def _hear_clock(self, change: Spectrum) -> None:
        """A clock that is off makes every correction a small delay, the same way each time. At
        30 ppm the higher tones have turned round before the filter has learnt them, so the
        filter is turned along with them."""
        slope = -(self._tones * (self._path.conj() * change).imag.sum(axis=0)).sum()
        size = (self._tones**2 * _power(self._path).sum(axis=0)).sum() + _TINY
        turn = self._turn + _FOLLOW_CLOCK * np.clip(slope / size, -_MOST_TURN, _MOST_TURN)
        self._turn = float(np.clip(turn, -_MOST_TURN, _MOST_TURN))

    def _clock(self) -> Spectrum:
        return np.exp(-1j * self._turn * self._tones).astype(np.complex64)
