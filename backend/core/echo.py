"""Takes out of the microphone what the computer itself played.

Someone who listens on loudspeakers has the others on the microphone track too, so their words
would be written twice, once as the user's. Two steps, both on 32 ms blocks as they come:

1. `_Filter` learns how the computer's sound arrives at the microphone and subtracts it. It is a
   partitioned-block frequency-domain Kalman filter (Enzner and Vary 2006, Kuech 2014), which goes
   on learning while the user speaks. It also follows a clock that is off, because at 30 ppm the
   higher tones have turned round before the filter has learnt them.
2. `_Listener` tells the blocks in which the user speaks from those that hold only what the
   subtraction left over, which a recogniser would still read. The others are made silent.

A microphone that does not hear the loudspeaker comes back as it was. The numbers were chosen with
`scripts/m0/echo`; `docs/m0/echo.md` has the results.
"""

from __future__ import annotations

from collections import deque

import numpy as np
from numpy.typing import NDArray

Samples = NDArray[np.int16]
Sound = NDArray[np.float32]
Spectrum = NDArray[np.complex64]

BLOCK = 512
_PARTS = 12
"""The filter reaches this many blocks back, 384 ms: the way through the sound card and the room."""
_KEEPS = 0.999
_FIRST_DOUBT = 0.1
_LEAST_PATH = 1e-2
_FOLLOW_CLOCK = 0.05
_MOST_TURN = 0.1
"""Samples a block, 200 ppm."""

_BANDS = np.array([12, 15, 18, 21, 26, 31, 38, 46, 55, 67, 81, 98, 119, 144, 175, 211, 256])
"""190 Hz to 4 kHz."""
_AROUND = 3
_LEAK_SHARE = 0.3
_NOISE_SHARE = 0.1
_STEP = 0.01
_MOST_LEAK = 0.0
_USER_FROM = 0.3
_MIN_USER = 4
_PAD = 6
_AUDIBLE = 1.0
_ECHO_BEFORE = 3
_ECHO_AFTER = 12
LATENCY_BLOCKS = _AROUND + _MIN_USER + _PAD

SETTINGS_KEY = "|".join(
    map(
        str,
        (
            "echo1",
            *(BLOCK, _PARTS, _KEEPS, _FIRST_DOUBT, _LEAST_PATH, _FOLLOW_CLOCK, _MOST_TURN),
            *(_AROUND, _LEAK_SHARE, _NOISE_SHARE, _STEP, _MOST_LEAK, _USER_FROM),
            *(_MIN_USER, _PAD, _AUDIBLE, _ECHO_BEFORE, _ECHO_AFTER),
        ),
    )
)
_TINY = 1e-6
_FULL_SCALE = 32768

USER, ECHO, NEITHER = "u", "e", "-"
"""What a block holds, as letters, so that a run of blocks is a text that can be searched."""


def _spectrum(sound: Sound) -> Spectrum:
    """Of each row. numpy keeps single precision here and in `_sound`; `asarray` only tells the
    type checker."""
    return np.asarray(np.fft.rfft(sound), np.complex64)


def _sound(spectrum: Spectrum) -> Sound:
    return np.asarray(np.fft.irfft(spectrum), np.float32)


def _power(spectrum: Spectrum) -> Sound:
    return spectrum.real**2 + spectrum.imag**2


class _Filter:
    def __init__(self) -> None:
        shape = (_PARTS, BLOCK + 1)
        self._played = np.zeros(shape, np.complex64)
        self._path = np.zeros(shape, np.complex64)
        self._doubt = np.full(shape, _FIRST_DOUBT, np.float32)
        self._rest = np.zeros(BLOCK + 1, np.float32)
        self._before = np.zeros(BLOCK, np.float32)
        self._turn = 0.0
        self._tones = (np.pi * np.arange(BLOCK + 1) / BLOCK).astype(np.float32)

    def echo(self, mic: Sound, system: Sound) -> Sound:
        """What of `mic` is the computer's sound, by what was learnt before this block."""
        self._played = np.roll(self._played, 1, axis=0)
        self._played[0] = _spectrum(np.concatenate([self._before, system]))
        self._before = system
        if not self._played.any():
            self._path *= self._clock()
            return np.zeros(BLOCK, np.float32)
        echo = _sound((self._played * self._path).sum(axis=0))[BLOCK:]
        self._learn(_spectrum(np.concatenate([np.zeros(BLOCK, np.float32), mic - echo])))
        return echo

    def _learn(self, missed: Spectrum) -> None:
        self._rest = (self._rest + _power(missed)) / 2
        loud = _power(self._played)
        gain = self._doubt / ((self._doubt * loud).sum(axis=0) / 2 + self._rest + _TINY)
        reach = _sound(gain * self._played.conj() * missed)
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
        """A clock that is off makes every correction a small delay, the same way each time."""
        slope = -(self._tones * (self._path.conj() * change).imag.sum(axis=0)).sum()
        size = (self._tones**2 * _power(self._path).sum(axis=0)).sum() + _TINY
        turn = self._turn + _FOLLOW_CLOCK * np.clip(slope / size, -_MOST_TURN, _MOST_TURN)
        self._turn = float(np.clip(turn, -_MOST_TURN, _MOST_TURN))

    def _clock(self) -> Spectrum:
        return np.exp(-1j * self._turn * self._tones).astype(np.complex64)


class _Listener:
    """Tells whose sound is left in a block. The answer is about the block `_AROUND + 1` before the
    last one it was given.

    What the subtraction leaves of an echo is a share of that echo which stays about the same in
    each band of tones, so it learns that share and takes what is louder for the user."""

    def __init__(self) -> None:
        bands = len(_BANDS) - 1
        self._window = np.hanning(2 * BLOCK).astype(np.float32)
        self._before = np.zeros((2, BLOCK), np.float32)
        self._recent: deque[Sound] = deque(maxlen=2 * _AROUND + 1)
        self._noise = np.full(bands, 3.0, np.float32)
        self._leak = np.zeros(bands, np.float32)

    def hear(self, rest: Sound, echo: Sound) -> str:
        now = np.stack([rest, echo])
        spectra = _spectrum(np.concatenate([self._before, now], axis=1) * self._window)
        self._before = now
        power = _power(spectra)[:, : _BANDS[-1]]
        self._recent.append(np.add.reduceat(power, _BANDS[:-1], axis=1))
        heard, expected = np.mean(self._recent, axis=0)
        self._noise += _STEP * (_NOISE_SHARE - (np.log10(heard + _TINY) < self._noise))
        noise = 10**self._noise
        if expected.sum() < _AUDIBLE * noise.sum():
            return NEITHER
        ratio = np.log10((heard + noise) / (expected + noise / 10))
        self._leak += _STEP * (_LEAK_SHARE - (ratio < self._leak))
        self._leak = np.minimum(self._leak, _MOST_LEAK)
        usual = 10**self._leak * expected + 2 * noise
        return USER if np.log10((heard + noise) / usual).mean() > _USER_FROM else ECHO


class EchoRemover:
    """The microphone without the computer's sound, for two tracks that come in pieces."""

    def __init__(self) -> None:
        self._filter = _Filter()
        self._listener = _Listener()
        self._rest = np.zeros((2, 0), np.int16)
        self._held: deque[Sound] = deque()
        self._heard = NEITHER * (_ECHO_AFTER + LATENCY_BLOCKS - _AROUND)
        """One letter for each block from `_ECHO_AFTER` before the oldest held one."""
        self._gain = 1.0

    def feed(self, mic: Samples, system: Samples) -> Samples:
        """Takes as much of both tracks and gives back what is settled by now, which is
        `LATENCY_BLOCKS` blocks and the unfinished one behind."""
        tracks = np.concatenate([self._rest, np.stack([mic, system])], axis=1)
        whole = tracks.shape[1] // BLOCK * BLOCK
        self._rest = tracks[:, whole:]
        done: list[Samples] = []
        for at in range(0, whole, BLOCK):
            mine, played = tracks[:, at : at + BLOCK].astype(np.float32) / _FULL_SCALE
            done += self._take(mine, played)
        return np.concatenate(done) if done else np.zeros(0, np.int16)

    def flush(self) -> Samples:
        """What was still held back. The tracks have ended."""
        left = self._rest.shape[1]
        waiting = len(self._held) * BLOCK + left
        silence = np.zeros((LATENCY_BLOCKS + 1) * BLOCK - left, np.int16)
        last = self.feed(silence, silence)[:waiting]
        self._held.clear()
        return last

    def _take(self, mic: Sound, system: Sound) -> list[Samples]:
        echo = self._filter.echo(mic, system)
        rest = mic - echo
        if rest @ rest > mic @ mic:
            rest = mic
        self._held.append(rest)
        self._heard = self._heard[1:] + self._listener.hear(rest, echo)
        if len(self._held) <= LATENCY_BLOCKS:
            return []
        before, self._gain = self._gain, float(self._audible())
        out = self._held.popleft() * np.linspace(before, self._gain, BLOCK, dtype=np.float32)
        return [np.clip(np.rint(out * _FULL_SCALE), -32768, 32767).astype(np.int16)]

    def _audible(self) -> bool:
        """Whether the oldest held block is: when the user speaks near it, or no echo is near."""
        near_user = self._heard[_ECHO_AFTER - _PAD - _MIN_USER + 1 :]
        near_echo = self._heard[: _ECHO_AFTER + _ECHO_BEFORE + 1]
        return USER * _MIN_USER in near_user or ECHO not in near_echo
