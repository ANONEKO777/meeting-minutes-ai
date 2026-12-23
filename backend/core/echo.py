"""Takes out of the microphone what the computer itself played.

Someone who listens on loudspeakers has the others on the microphone track too, so their words
would be written twice, once as the user's. `EchoRemover` learns how the computer's sound arrives
at the microphone and subtracts it. It is a partitioned-block frequency-domain Kalman filter
(Enzner and Vary 2006, Kuech 2014), which goes on learning while the user speaks.

What it leaves of an echo is some 15 dB weaker, and when nobody else speaks the voice detector still
hears speech in that. Where the rest is far below the echo that was taken out, it is silenced. A
user that much weaker than the loudspeaker could not be understood anyway. In a recording the tones
that are no louder than such a remainder are turned down first, which sets the user further apart
from it. The measurements are in `docs/m0/echo.md`.
"""

from __future__ import annotations

from copy import deepcopy

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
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
_REMAINS = 10**-1.2
"""How much of an echo's power is taken to be left of it, somewhat more than is usual."""
_LEAST_GAIN = 0.03
_FAR_BELOW = 10**-1.8
"""Of the power of the echo."""
_AROUND = 12
"""How many blocks before and after count for that, 0.4 s each, so that a weak sound inside a word
is judged with the rest of the word."""
PIECE = 4096 * BLOCK
"""131 s, how much of a recording to give `remove_recorded` at once. A loudspeaker that is switched
on late in a piece is learnt from only what is left of the piece."""
AHEAD = 160
"""Samples, 10 ms, that the computer's track of a recording is given ahead of the microphone. The
filter only looks back, so it needs an echo that comes later, also when the two tracks are a little
off or hold the very same sound."""

SETTINGS_KEY = (
    f"echo2|{BLOCK}|{_PARTS}|{_KEEPS}|{_FIRST_DOUBT}|{_LEAST_PATH}|{_FOLLOW_CLOCK}|{_MOST_TURN}"
    f"|{_REMAINS}|{_LEAST_GAIN}|{_FAR_BELOW}|{_AROUND}|{PIECE}|{AHEAD}"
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


def _samples(sound: Sound) -> Samples:
    return np.clip(np.rint(sound * _FULL_SCALE), -_FULL_SCALE, _FULL_SCALE - 1).astype(np.int16)


def _power(spectrum: Spectrum) -> Sound:
    return spectrum.real**2 + spectrum.imag**2


class _Filter:
    """What was learnt of the way from the loudspeaker to the microphone. That way changes slowly,
    so the blocks may be given in the order of time or against it."""

    def __init__(self) -> None:
        shape = (_PARTS, BLOCK + 1)
        self._path = np.zeros(shape, np.complex64)
        self._doubt = np.full(shape, _FIRST_DOUBT, np.float32)
        self._missed = np.zeros(BLOCK + 1, np.float32)
        self._turn = 0.0
        self._tones = (np.pi * np.arange(BLOCK + 1) / BLOCK).astype(np.float32)

    def turn_round(self) -> None:
        """From here on time runs the other way."""
        self._turn = -self._turn

    def echo(self, heard: Sound, played: Spectrum) -> Sound:
        """What of `heard` is the computer's sound, by what the other blocks taught. `played` is
        that sound, this block first and then the ones before it."""
        if not played.any():
            self._path *= self._clock()
            return np.zeros(BLOCK, np.float32)
        echo = _sound((played * self._path).sum(axis=0))[BLOCK:]
        rest = _spectrum(np.concatenate([np.zeros(BLOCK, np.float32), heard - echo]))
        self._learn(rest, played)
        return echo

    def _learn(self, rest: Spectrum, played: Spectrum) -> None:
        self._missed = (self._missed + _power(rest)) / 2
        loud = _power(played)
        gain = self._doubt / ((self._doubt * loud).sum(axis=0) / 2 + self._missed + _TINY)
        reach = _sound(gain * played.conj() * rest)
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


class EchoRemover:
    """For one meeting, whose two tracks come in pieces of the same length, in whole `BLOCK`s. It
    remembers what it learnt."""

    def __init__(self) -> None:
        self._filter = _Filter()
        self._before = np.zeros(_PARTS * BLOCK, np.float32)
        self._powers = np.zeros((2, _AROUND), np.float32)

    def remove(self, mic: Samples, system: Samples) -> Samples:
        """`mic` without the computer's sound, by what was learnt before each moment. A piece may
        be empty."""
        if not len(mic):
            return mic
        heard, played = self._hear(mic, system)
        rest = _quietest(mic, [heard - _echo(self._filter, heard, played)])
        return self._silence_echoes(rest, _loudness(mic) - _loudness(rest), after=0)

    def remove_recorded(self, mic: Samples, system: Samples) -> Samples:
        """The same for a piece that need not be used at once. It is gone over a second time from
        its end, so that what comes later teaches too: the first words of a meeting, or the first
        after a loudspeaker is switched on, are heard before the filter knows the way."""
        heard, played = self._hear(mic, system)
        forward = _echo(self._filter, heard, played)
        back = deepcopy(self._filter)
        back.turn_round()
        backward = _echo(back, heard[::-1], played[::-1])[::-1]
        rest = _quietest(mic, [heard - forward, heard - backward])
        echo = _loudness(mic) - _loudness(rest)
        return self._silence_echoes(_turn_down(rest, echo), echo, after=_AROUND)

    def _hear(self, mic: Samples, system: Samples) -> tuple[Sound, Spectrum]:
        """The blocks of the microphone, and for each the computer's sound of that block and of
        the `_PARTS - 1` before it."""
        sound = np.concatenate([self._before, _loudness(system)])
        self._before = sound[-_PARTS * BLOCK :]
        spectra = _spectrum(sliding_window_view(sound, 2 * BLOCK)[::BLOCK])
        played = sliding_window_view(spectra, _PARTS, axis=0)[..., ::-1]
        return _loudness(mic).reshape(-1, BLOCK), played.transpose(0, 2, 1)

    def _silence_echoes(self, rest: Samples, echo: Sound, *, after: int) -> Samples:
        """`rest` without the blocks where next to nothing is left beside the echo, judged with
        `_AROUND` blocks before each and `after` blocks behind it."""
        powers = np.stack([_block_power(_loudness(rest)), _block_power(echo)])
        powers = np.concatenate([self._powers, powers], axis=1)
        self._powers = powers[:, -_AROUND:]
        padded = np.pad(powers, ((0, 0), (0, after)))
        left, taken = sliding_window_view(padded, _AROUND + 1 + after, axis=1).sum(axis=2)
        return np.where(np.repeat(left < _FAR_BELOW * taken, BLOCK), np.int16(0), rest)


def _turn_down(rest: Samples, echo: Sound) -> Samples:
    """`rest` with each tone the weaker the closer it is to what is usually left of `echo`."""
    window = np.sqrt(np.hanning(2 * BLOCK + 1)[:-1]).astype(np.float32)

    def spectra(sound: Sound) -> Spectrum:
        """Of every two blocks that follow each other, with silence around the whole."""
        spans = sliding_window_view(np.pad(sound, BLOCK), 2 * BLOCK)[::BLOCK]
        return _spectrum(np.asarray(spans * window, np.float32))

    def steady(power: Sound) -> Sound:
        around = np.pad(power, ((1, 1), (0, 0)))
        return np.asarray((around[:-2] + 2 * power + around[2:]) / 4, np.float32)

    left = spectra(_loudness(rest))
    share = steady(_power(spectra(echo))) / (steady(_power(left)) + _TINY)
    turned = _sound(left * np.clip(1 - _REMAINS * share, _LEAST_GAIN, 1)) * window
    joined = turned[:-1, BLOCK:] + turned[1:, :BLOCK]
    return _samples(np.asarray(joined.ravel(), np.float32))


def _block_power(sound: Sound) -> Sound:
    return (sound.reshape(-1, BLOCK) ** 2).sum(axis=1)


def _echo(filter: _Filter, heard: Sound, played: Spectrum) -> Sound:
    out = np.empty_like(heard)
    for at, block in enumerate(heard):
        out[at] = filter.echo(block, played[at])
    return out


def _quietest(mic: Samples, rests: list[Sound]) -> Samples:
    """For each block the rest that has least left in it. One that is louder than the microphone
    was did not take out an echo: a headset was plugged in, for example."""
    blocks = mic.reshape(-1, BLOCK).copy()
    least = _block_power(_loudness(blocks))
    for rest in rests:
        power = _block_power(rest)
        better = power < least
        blocks[better] = _samples(rest[better])
        least = np.minimum(least, power)
    return blocks.ravel()
