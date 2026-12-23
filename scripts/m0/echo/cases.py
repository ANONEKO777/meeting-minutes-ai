"""Two-track meetings with a known answer, made from the AliMeeting headset recordings.

The microphone is one person's headset, silent outside that person's turns. The computer's sound is
the other people of a different meeting, so the two talk at once far more often than people in one
meeting do, and neither track holds a trace of the other. What the loudspeaker adds to the
microphone is that sound clipped softly like a small speaker, moved by a clock that is off, played
through a made-up room and added at a chosen level against the user's own voice.

In `CONDITIONS` the user talks a lot. In `QUIET` the user is silent throughout or speaks a sixth of
the time, as one of six people does.

The meetings are the ones `scripts/m0/diar/prepare.py` (branch `m0-diar`) writes.
"""

from __future__ import annotations

import json
import os
import wave
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray

RATE = 16_000
M0 = Path(os.environ.get("M0_WORK", r"D:\WebProject\meeting-minutes-ai\.work\m0"))
MEETINGS = M0 / "diar" / "meetings"
LENGTH_S = 300
SPEECH_RMS = 0.05
"""What `prepare.py` brings the speech of every headset to."""
ROOM_NOISE_RMS = 0.0005

Audio = NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class Said:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    condition: str
    mic: Audio
    system: Audio
    user: Audio
    """What the microphone would hold if it heard only the user."""
    mine: tuple[Said, ...]
    others: tuple[Said, ...]


LOUDSPEAKER_DB = {"speaker-25": -25, "speaker-15": -15, "speaker-5": -5, "speaker+5": 5}
CONDITIONS = (
    "headset",
    "headset-leak",
    *LOUDSPEAKER_DB,
    "speaker-5-steady",
    "switched-on",
    "switched-off",
    "returned-voice",
    "same-room",
    "room-microphone",
)
"""`headset-leak`: the headset's own speaker at -45 dB. `speaker-5-steady`: as
`speaker-5` with a clock that is right. `switched-on`, `switched-off`: as `speaker-5`, with a
headset for the first or the last half. `returned-voice`: as `speaker-5`, and a
remote person's loudspeaker sends the user's voice back 250 ms later. `same-room`: the headsets as
they were recorded, all in one room. `room-microphone`: the microphone in the middle of that room,
while the others' voices also come back over the network 150 ms later."""


@dataclass(frozen=True, slots=True)
class Quiet:
    user: Literal["silent", "seldom"]
    db: int
    delay_ms: int
    noise: bool


COPIES = {f"copy {ms} ms": ms for ms in (0, 10, 50)}
"""The microphone track is the computer's track that much later, without a room or any noise."""
_DELAY_MS = {
    **{(-15, True): 10, (-5, True): 50, (5, True): 250},
    **{(-15, False): 50, (-5, False): 250, (5, False): 10},
}
QUIET = {
    f"{user} {db:+} {ms}ms {'noise' if noise else 'still'}": Quiet(user, db, ms, noise)
    for user, ((db, noise), ms) in product(("silent", "seldom"), _DELAY_MS.items())
}
"""`noise` is that of the room, `still` is without any."""
NAMES = tuple(
    f"R{name}"
    for name in (
        "8001_M8004",
        "8003_M8001",
        "8007_M8010",
        "8007_M8011",
        "8008_M8013",
        "8009_M8018",
        "8009_M8019",
        "8009_M8020",
    )
)
TUNING = NAMES[::2]


def _said(corpus: str, name: str) -> list[Said]:
    raw = json.loads((MEETINGS / corpus / f"{name}.json").read_text(encoding="utf-8"))
    return [Said(s["start"], s["end"], s["text"]) for s in raw["said"]]


def window(name: str) -> int:
    """The second at which the user's busiest five minutes begin."""
    said = _said("ali-mic-gated", name)

    def spoken(start: int) -> int:
        end = start + LENGTH_S * 1000
        return sum(max(0, min(s.end_ms, end) - max(s.start_ms, start)) for s in said)

    last = max(s.end_ms for s in said) - LENGTH_S * 1000
    return max(range(0, last, 30_000), key=spoken) // 1000


def _cut(corpus: str, name: str, start_s: int) -> tuple[Audio, tuple[Said, ...]]:
    with wave.open(str(MEETINGS / corpus / f"{name}.wav"), "rb") as reader:
        reader.setpos(start_s * RATE)
        raw = reader.readframes(LENGTH_S * RATE)
    first, last = start_s * 1000, (start_s + LENGTH_S) * 1000
    said = tuple(
        Said(s.start_ms - first, s.end_ms - first, s.text)
        for s in _said(corpus, name)
        if first <= s.start_ms and s.end_ms <= last
    )
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0, said


def _seldom(voice: Audio, said: tuple[Said, ...], seed: int) -> tuple[Audio, tuple[Said, ...]]:
    """Some of the turns, until they add up to a sixth of the time. The rest is silence, as it is
    between turns already."""
    chosen: list[Said] = []
    left_ms = LENGTH_S * 1000 // 6
    order: list[int] = np.random.default_rng(seed).permutation(len(said)).tolist()
    for turn in (said[at] for at in order):
        if left_ms <= 0:
            break
        chosen.append(turn)
        left_ms -= turn.end_ms - turn.start_ms
    out = np.zeros_like(voice)
    for turn in chosen:
        part = slice(turn.start_ms * RATE // 1000, turn.end_ms * RATE // 1000)
        out[part] = voice[part]
    return out, tuple(sorted(chosen, key=lambda turn: turn.start_ms))


def through(sound: Audio, response: NDArray[np.float64]) -> Audio:
    size = 1 << int(np.ceil(np.log2(len(sound) + len(response))))
    spectrum = np.fft.rfft(sound, size) * np.fft.rfft(response, size)
    return np.asarray(np.fft.irfft(spectrum, size)[: len(sound)], np.float32)


def room(
    rng: np.random.Generator, delay_ms: float, reverb_s: float, direct_db: float
) -> NDArray[np.float64]:
    """A direct sound and a dying tail of noise that is `direct_db` weaker in all."""
    length = int(RATE * (delay_ms / 1000 + reverb_s))
    first = int(delay_ms * RATE / 1000)
    response = np.zeros(length + 1)
    after = np.arange(length + 1 - first) / RATE
    tail = rng.normal(size=len(after)) * 10 ** (-3 * after / reverb_s)
    tail[: RATE // 500] = 0
    response[first:] = tail * np.sqrt(10 ** (-direct_db / 10) / np.sum(tail**2))
    response[first] = 1.0
    return response


def small_speaker(sound: Audio, drive: float) -> Audio:
    """No bass below about 250 Hz, and peaks pressed flat, one side more than the other."""
    size = len(sound)
    spectrum = np.fft.rfft(sound)
    hertz = np.fft.rfftfreq(size, 1 / RATE)
    spectrum *= 1 / np.sqrt(1 + (250 / np.maximum(hertz, 1)) ** 4)
    thin = np.asarray(np.fft.irfft(spectrum, size), np.float32)
    pushed = thin * drive / SPEECH_RMS
    return ((np.tanh(pushed + 0.1) - np.tanh(0.1)) * SPEECH_RMS / drive).astype(np.float32)


def off_clock(sound: Audio, ppm: float) -> Audio:
    """Four times as many samples first, so that reading between two of them adds no error that
    counts."""
    fine = np.asarray(np.fft.irfft(np.fft.rfft(sound) * 4, len(sound) * 4), np.float32)
    at = np.arange(len(sound), dtype=np.float64) * (1 + ppm * 1e-6) * 4
    return np.interp(at, np.arange(len(fine)), fine).astype(np.float32)


def level(sound: Audio) -> float:
    """The loudness of the parts that are not silence."""
    blocks = sound[: len(sound) // 512 * 512].reshape(-1, 512)
    power: NDArray[np.float32] = (blocks**2).mean(axis=1)
    return float(np.sqrt(np.mean(power[power > SPEECH_RMS**2 / 100])))


def recorded(sound: Audio) -> Audio:
    """As the recorder writes it: 16 bits, cut off at full scale."""
    return np.asarray(np.clip(np.round(sound * 32768), -32768, 32767) / 32768, np.float32)


def make(name: str, condition: str) -> Case:
    index = NAMES.index(name)
    rng = np.random.default_rng(index)
    quiet = QUIET.get(condition)
    start = window(name)
    noise = rng.normal(scale=ROOM_NOISE_RMS, size=LENGTH_S * RATE).astype(np.float32)
    if condition in ("same-room", "room-microphone"):
        late = 150 * RATE // 1000 if condition == "room-microphone" else 0
        mic, mine = _cut("ali-far" if late else "ali-mic", name, start)
        system, others = _cut("ali-system", name, start)
        user, _ = _cut("ali-mic-gated", name, start)
        if late:
            mic = mic * np.float32(SPEECH_RMS / np.std(mic))
            system = np.concatenate([np.zeros(late, np.float32), system[:-late]])
            others = tuple(Said(s.start_ms + 150, s.end_ms + 150, s.text) for s in others)
        return Case(
            name, condition, recorded(mic + noise), recorded(system), user + noise, mine, others
        )
    voice, mine = _cut("ali-mic-gated", name, start)
    if quiet and quiet.user == "seldom":
        voice, mine = _seldom(voice, mine, seed=index)
    other = NAMES[(index + 3) % len(NAMES)]
    system, others = _cut("ali-system-gated", other, window(other))
    if condition in COPIES:
        late = COPIES[condition] * RATE // 1000
        mic = np.concatenate([np.zeros(late, np.float32), system])[: len(system)]
        return Case(name, condition, recorded(mic), recorded(system), voice * 0, (), others)
    if condition.startswith("headset"):
        user = voice + noise
        leak = through(system, room(rng, 1, 0.05, 10))
        gain = 10 ** (-45 / 20) if condition == "headset-leak" else 0
        return Case(name, condition, recorded(user + leak * gain), system, user, mine, others)
    reverb_s = rng.uniform(0.2, 0.6)
    voice = through(voice, room(rng, 0, reverb_s, rng.uniform(3, 10)))
    if condition == "returned-voice":
        system = np.asarray(system + through(voice, room(rng, 250, 0.3, 3)) * 0.2, np.float32)
    played = small_speaker(system, rng.uniform(0.1, 0.5))
    ppm = rng.uniform(-50, 50)
    if condition != "speaker-5-steady":
        played = off_clock(played, ppm)
    delay_ms = rng.uniform(5, 300)
    db = LOUDSPEAKER_DB.get(condition, -5)
    if quiet:
        delay_ms, db = quiet.delay_ms, quiet.db
    heard = through(played, room(rng, delay_ms, reverb_s, rng.uniform(-3, 6)))
    gain = 10 ** (db / 20) * level(voice) / level(heard)
    if quiet and not quiet.noise:
        noise = noise * 0
    if quiet and quiet.user == "silent":
        voice, mine = voice * 0, ()
    if condition == "switched-on":
        heard[: len(heard) // 2] = 0
    if condition == "switched-off":
        heard[len(heard) // 2 :] = 0
    mic = recorded(np.asarray(voice + noise + heard * gain, np.float32))
    return Case(name, condition, mic, recorded(system), voice + noise, mine, others)
