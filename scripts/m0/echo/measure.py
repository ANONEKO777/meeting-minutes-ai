"""What each way of dealing with the loudspeaker leaves on the microphone track.

    model_slot.py --need-gb 1.5 -- python scripts/m0/echo/measure.py <silero_vad.onnx>

The app's own voice detector reads the track after each way, because what it lets through is what
gets recognised. Two numbers for each condition:

- `left`: seconds taken for the user's speech, for every minute the others speak, while the user
  is silent. The first and last 0.3 s next to the user's speech do not count.
- `lost`: the share of the user's speech that is no longer found, while others speak and while
  nobody else does. The reference is the detector on the user's voice alone.
"""

from __future__ import annotations

import sys
import wave
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import numpy as np
from cases import CONDITIONS, NAMES, RATE, TUNING, Audio, make
from numpy.typing import NDArray

from backend.core.echo import BLOCK, EchoRemover
from backend.core.model import Span
from backend.core.vad import SileroVad

Pcm = NDArray[np.int16]
WAYS = ("untouched", "envelope 0.7", "envelope 0.8", "drop only", "subtract only", "both")
STEP = 10 * RATE


class SubtractOnly(EchoRemover):
    def _audible(self) -> bool:
        return True


def pcm(sound: Audio) -> Pcm:
    return np.clip(np.round(sound * 32768), -32768, 32767).astype(np.int16)


def removed(remover: EchoRemover, mic: Pcm, system: Pcm) -> Pcm:
    parts = [
        remover.feed(mic[i : i + STEP], system[i : i + STEP]) for i in range(0, len(mic), STEP)
    ]
    return np.concatenate([*parts, remover.flush()])


def drop_only(mic: Pcm, clean: Pcm) -> Pcm:
    """The microphone as it is, silent where `clean` is."""
    whole = len(mic) // BLOCK * BLOCK
    silent = ~clean[:whole].reshape(-1, BLOCK).any(axis=1)
    out = mic.copy()
    out[:whole].reshape(-1, BLOCK)[silent] = 0
    return out


def write_wav(wav: Path, sounds: Iterable[Pcm]) -> None:
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        for sound in sounds:
            out.writeframes(sound.tobytes())


def speech(vad: SileroVad, sound: Pcm) -> list[Span]:
    with TemporaryDirectory() as folder:
        wav = Path(folder) / "track.wav"
        write_wav(wav, [sound])
        return vad.speech(wav, progress=lambda _: None, cancel=Event())


def unlike(mic: Pcm, system: Pcm, spans: list[Span], limit: float) -> list[Span]:
    """The stretches whose loudness does not rise and fall with the computer's sound at any delay
    up to 450 ms."""

    def loudness(sound: Pcm) -> NDArray[np.float64]:
        blocks = sound[: len(sound) // 160 * 160].reshape(-1, 160).astype(np.float64)
        return np.log10(np.mean(blocks**2, axis=1) + 100)

    mine, played = loudness(mic), loudness(system)

    def likeness(span: Span) -> float:
        first, last = span.start_ms // 10, min(span.end_ms // 10, len(mine))
        return max(
            float(np.corrcoef(mine[first:last], played[first - lag : last - lag])[0, 1])
            if played[first - lag : last - lag].std() > 0
            else 0.0
            for lag in range(min(45, first + 1))
        )

    return [span for span in spans if likeness(span) < limit]


def covered(spans: list[Span], length_ms: int, around_ms: int = 0) -> NDArray[np.bool_]:
    """For every 10 ms."""
    out = np.zeros(length_ms // 10, np.bool_)
    for span in spans:
        out[max(0, span.start_ms - around_ms) // 10 : (span.end_ms + around_ms) // 10] = True
    return out


def measure(job: tuple[Path, str, str]) -> dict[str, NDArray[np.int64]]:
    """For each way: left, others, lost and spoken while others speak, the same two alone."""
    model, name, condition = job
    vad = SileroVad(model)
    case = make(name, condition)
    mic, system = pcm(case.mic), pcm(case.system)
    clean = removed(EchoRemover(), mic, system)
    before = speech(vad, mic)
    found = {
        "untouched": before,
        "envelope 0.7": unlike(mic, system, before, 0.7),
        "envelope 0.8": unlike(mic, system, before, 0.8),
        "drop only": speech(vad, drop_only(mic, clean)),
        "subtract only": speech(vad, removed(SubtractOnly(), mic, system)),
        "both": speech(vad, clean),
    }
    length_ms = len(mic) * 1000 // RATE
    user, others = speech(vad, pcm(case.user)), speech(vad, system)
    mine, near_mine = covered(user, length_ms), covered(user, length_ms, 300)
    theirs, near_theirs = covered(others, length_ms), covered(others, length_ms, 300)
    out: dict[str, NDArray[np.int64]] = {}
    for way, spans in found.items():
        heard = covered(spans, length_ms)
        lost = mine & ~heard
        counts = (
            heard & ~near_mine,
            theirs,
            lost & near_theirs,
            mine & near_theirs,
            lost & ~near_theirs,
            mine & ~near_theirs,
        )
        out[way] = np.array([part.sum() for part in counts])
    return out


def main() -> None:
    model = Path(sys.argv[1])
    held_out = [name for name in NAMES if name not in TUNING]
    jobs = [(model, name, condition) for condition in CONDITIONS for name in NAMES]
    with ProcessPoolExecutor(8) as pool:
        results = dict(zip([job[1:] for job in jobs], pool.map(measure, jobs), strict=True))
    for title, names in (("tuning", TUNING), ("held out", held_out)):
        print(f"\n{title}: left s/min | lost % while others speak, alone")
        print(f"{'':18}", *(f"{way:>18}" for way in WAYS))
        for condition in CONDITIONS:
            cells: list[str] = []
            for way in WAYS:
                n = np.sum([results[name, condition][way] for name in names], axis=0)
                left = 60 * n[0] / max(n[1], 1)
                lost, alone = 100 * n[2] / max(n[3], 1), 100 * n[4] / max(n[5], 1)
                cells.append(f"{left:5.1f} |{lost:5.1f} {alone:4.1f}")
            print(f"{condition:18}", *(f"{cell:>18}" for cell in cells))


if __name__ == "__main__":
    main()
