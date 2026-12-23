from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from backend.core.echo import BLOCK, PIECE, EchoRemover

RATE = 16_000
Sound = NDArray[np.float64]


def talk(seconds: float, who: int, level: float = 3000) -> Sound:
    """Syllables of noise with pauses, unlike those of anyone else, and like a voice weaker the
    higher the tone."""
    rng = np.random.default_rng(who)
    count = int(seconds * RATE)
    loud = np.repeat(rng.choice([0.0, 0.3, 1.0], count // 2400 + 1), 2400)[:count]
    noise = np.convolve(rng.normal(size=count), 0.85 ** np.arange(60) * 0.53)[:count]
    return noise * loud * level


def silence(seconds: float) -> Sound:
    return np.zeros(int(seconds * RATE))


def heard(played: Sound, *, delay_ms: int, gain: float) -> Sound:
    """`played` as it arrives at the microphone from a small speaker in a room."""
    rng = np.random.default_rng(99)
    late = delay_ms * RATE // 1000
    room = rng.normal(size=1600) * np.exp(-np.arange(1600) / 300) * 0.1
    room[0] = 1
    pressed = np.tanh(played / 9000) * 9000
    return np.concatenate([np.zeros(late), np.convolve(pressed, room)])[: len(played)] * gain


def pcm(sound: Sound) -> NDArray[np.int16]:
    hiss = np.random.default_rng(7).normal(scale=10, size=len(sound))
    return np.clip(sound + hiss, -32768, 32767).astype(np.int16)


def cleaned(mic: NDArray[np.int16], system: NDArray[np.int16], blocks: int = 100):
    """Given to the remover in pieces of so many blocks. The end that fills no block is left out."""
    remover, step = EchoRemover(), blocks * BLOCK
    whole = len(mic) // BLOCK * BLOCK
    parts = [slice(at, min(at + step, whole)) for at in range(0, whole, step)]
    return np.concatenate([remover.remove(mic[part], system[part]) for part in parts])


def cleaned_whole(mic: NDArray[np.int16], system: NDArray[np.int16]) -> NDArray[np.int16]:
    """As the full run does it, with the recording at hand."""
    remover, whole = EchoRemover(), len(mic) // BLOCK * BLOCK
    parts = [slice(at, min(at + PIECE, whole)) for at in range(0, whole, PIECE)]
    return np.concatenate([remover.remove_recorded(mic[p], system[p]) for p in parts])


def loudness(sound: NDArray[np.int16], start_s: float, end_s: float) -> float:
    return float(np.std(sound[int(start_s * RATE) : int(end_s * RATE)]))


def kept(sound: NDArray[np.int16], user: Sound, start_s: float, end_s: float) -> float:
    """1.0 when the stretch is the user's voice alone, 0.0 when nothing of it is left."""
    part = slice(int(start_s * RATE), int(end_s * RATE))
    return float(np.corrcoef(sound[part], user[part])[0, 1])


@pytest.mark.parametrize(("delay_ms", "gain"), [(5, 0.1), (120, 0.5), (280, 1.5)])
def test_only_the_user_is_left_of_a_microphone_that_hears_the_loudspeaker(
    delay_ms: int, gain: float
) -> None:
    others = talk(60, who=1)
    user = np.concatenate([silence(30), talk(10, who=2), silence(20)])
    mic = pcm(heard(others, delay_ms=delay_ms, gain=gain) + user)
    clean = cleaned(mic, pcm(others))
    assert loudness(clean, 10, 29) < 0.15 * loudness(mic, 10, 29)
    assert loudness(clean, 42, 59) < 0.15 * loudness(mic, 42, 59)
    assert kept(clean, user, 30, 40) > 0.97


def test_a_clock_that_is_off_is_followed() -> None:
    others = talk(120, who=1)
    at = np.arange(len(others)) * (1 + 40e-6)
    drifted = np.interp(at, np.arange(len(others)), others)
    user = np.concatenate([silence(90), talk(10, who=2), silence(20)])
    mic = pcm(heard(drifted, delay_ms=60, gain=0.7) + user)
    clean = cleaned(mic, pcm(others))
    assert loudness(clean, 60, 89) < 0.15 * loudness(mic, 60, 89)
    assert kept(clean, user, 90, 100) > 0.97


def test_without_any_sound_of_the_computer_nothing_changes() -> None:
    mic = pcm(talk(10, who=2, level=60))
    for clean in (cleaned(mic, np.zeros_like(mic)), cleaned_whole(mic, np.zeros_like(mic))):
        assert np.array_equal(clean, mic[: len(clean)])


def test_with_a_headset_every_word_stays() -> None:
    user = np.concatenate([talk(30, who=2), silence(10), talk(20, who=3, level=300)])
    others = pcm(talk(60, who=1))
    for clean in (cleaned(pcm(user), others), cleaned_whole(pcm(user), others)):
        for start in range(0, 30, 5):
            assert kept(clean, user, start, start + 5) > 0.99
        for start in range(40, 60, 5):
            assert kept(clean, user, start, start + 5) > 0.97


def test_the_size_of_the_pieces_does_not_matter() -> None:
    others = talk(8, who=1)
    mic, system = pcm(heard(others, delay_ms=40, gain=0.5)), pcm(others)
    assert np.array_equal(cleaned(mic, system, blocks=1), cleaned(mic, system, blocks=1000))
    assert len(EchoRemover().remove(mic[:0], system[:0])) == 0


def test_a_loudspeaker_that_is_switched_on_later_is_learnt() -> None:
    others = talk(120, who=1)
    echo = heard(others, delay_ms=60, gain=0.5)
    echo[: 60 * RATE] = 0
    mic = pcm(echo)
    clean = cleaned(mic, pcm(others))
    assert loudness(clean, 90, 119) < 0.15 * loudness(mic, 90, 119)


@pytest.mark.parametrize("late_ms", [0, 10, 50])
def test_nothing_is_left_of_a_microphone_that_hears_only_the_computer(late_ms: int) -> None:
    system = np.clip(talk(26, who=1), -32768, 32767).astype(np.int16)
    mic = np.concatenate([np.zeros(late_ms * RATE // 1000, np.int16), system])[: len(system)]
    assert not cleaned_whole(mic, system).any()
    assert not cleaned(mic, system)[15 * RATE :].any()


def test_a_recording_is_clean_from_the_first_word() -> None:
    others = talk(60, who=1)
    mic = pcm(heard(others, delay_ms=120, gain=0.5))
    clean = cleaned_whole(mic, pcm(others))
    assert loudness(clean, 0, 5) < 0.1 * loudness(mic, 0, 5)


def test_a_recording_is_clean_at_once_when_the_loudspeaker_is_switched_on_or_off() -> None:
    others = talk(120, who=1)
    user = np.concatenate([silence(66), talk(10, who=2), silence(44)])
    on, off = (heard(others, delay_ms=60, gain=0.5) for _ in range(2))
    on[: 60 * RATE] = 0
    off[60 * RATE :] = 0
    for echo in (on, off):
        mic = pcm(echo + user)
        clean = cleaned_whole(mic, pcm(others))
        assert kept(clean, user, 66, 76) > 0.97
        for start in (0, 55, 61, 100):
            assert loudness(clean, start, start + 5) < 0.1 * loudness(
                pcm(on + off), start, start + 5
            )


@pytest.mark.parametrize("gain", [0.5, 1.5])
def test_a_recording_keeps_the_user_who_seldom_speaks(gain: float) -> None:
    others = talk(180, who=1)
    user = np.concatenate(
        [silence(5), talk(3, who=2), silence(121), talk(5, who=3), silence(40), talk(6, who=4)]
    )
    mic = pcm(heard(others, delay_ms=120, gain=gain) + user)
    clean = cleaned_whole(mic, pcm(others))
    for start, end in ((5, 8), (129, 134), (174, 179)):
        assert kept(clean, user, start, end) > 0.95
    assert loudness(clean, 20, 120) < 0.05 * loudness(mic, 20, 120)
