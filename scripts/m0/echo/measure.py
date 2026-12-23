"""What is left of the loudspeaker on the microphone track.

    model_slot.py --need-gb 1.5 -- python scripts/m0/echo/measure.py <silero_vad.onnx>

The app's own voice detector reads the track, because what it lets through is what gets recognised.
It reads it as it was recorded, after the filter alone, which is what the app did at first, and
after what the app does now, for live captions and for the full run. Two numbers for each:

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
from unittest.mock import patch

import numpy as np
from cases import CONDITIONS, COPIES, NAMES, QUIET, RATE, TUNING, Audio, make
from numpy.typing import NDArray

from backend.core import echo
from backend.core.audio import without_echo
from backend.core.echo import BLOCK, EchoRemover
from backend.core.model import Span
from backend.core.vad import SileroVad

Pcm = NDArray[np.int16]
WAYS = ("untouched", "filter", "live", "full")


def pcm(sound: Audio) -> Pcm:
    return np.clip(np.round(sound * 32768), -32768, 32767).astype(np.int16)


def ways(mic: Pcm, system: Pcm) -> dict[str, Pcm]:
    """The microphone track in each of `WAYS`."""
    whole = len(mic) // BLOCK * BLOCK
    mic, system = mic[:whole], system[:whole]
    with patch.object(echo, "_FAR_BELOW", 0.0):
        filtered = EchoRemover().remove(mic, system)
    return {
        "untouched": mic,
        "filter": filtered,
        "live": EchoRemover().remove(mic, system),
        "full": full(mic, system),
    }


def full(mic: Pcm, system: Pcm) -> Pcm:
    with TemporaryDirectory() as folder:
        tracks = Path(folder) / "mic.pcm", Path(folder) / "system.pcm"
        for path, sound in zip(tracks, (mic, system), strict=True):
            path.write_bytes(sound.tobytes())
        wav = Path(folder) / "mic.wav"
        without_echo(*tracks, wav)
        with wave.open(str(wav), "rb") as reader:
            return np.frombuffer(reader.readframes(len(mic)), dtype="<i2").astype(np.int16)


def write_wav(wav: Path, sounds: Iterable[Pcm]) -> None:
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        for sound in sounds:
            out.writeframes(sound.tobytes())


def speech(vad: SileroVad, sound: Pcm, played: Pcm | None = None) -> list[Span]:
    """`played` is what the computer played, when `sound` is the microphone's, as in the app."""
    with TemporaryDirectory() as folder:
        wav, other = Path(folder) / "track.wav", Path(folder) / "played.wav"
        write_wav(wav, [sound])
        if played is not None:
            write_wav(other, [played])
        return vad.speech(
            wav,
            played=None if played is None else other,
            progress=lambda _: None,
            cancel=Event(),
        )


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
    found = {way: speech(vad, sound, system) for way, sound in ways(mic, system).items()}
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
    conditions = (*CONDITIONS, *COPIES, *QUIET)
    jobs = [(model, name, condition) for condition in conditions for name in NAMES]
    with ProcessPoolExecutor(8) as pool:
        results = dict(zip([job[1:] for job in jobs], pool.map(measure, jobs), strict=True))
    for title, names in (("tuning", TUNING), ("held out", held_out)):
        print(f"\n{title}: left s/min | lost % while others speak, alone")
        print(f"{'':22}", *(f"{way:>18}" for way in WAYS))
        for condition in conditions:
            cells: list[str] = []
            for way in WAYS:
                n = np.sum([results[name, condition][way] for name in names], axis=0)
                left = 60 * n[0] / max(n[1], 1)
                lost, alone = 100 * n[2] / max(n[3], 1), 100 * n[4] / max(n[5], 1)
                cells.append(f"{left:5.1f} |{lost:5.1f} {alone:4.1f}")
            print(f"{condition:22}", *(f"{cell:>18}" for cell in cells))


if __name__ == "__main__":
    main()
