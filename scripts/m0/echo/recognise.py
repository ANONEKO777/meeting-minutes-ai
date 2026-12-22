"""Whether fewer words are written twice, and whether the user's own words survive.

    model_slot.py --need-gb 3 -- python scripts/m0/echo/recognise.py <models-cache folder>

Runs the app's recogniser, with the app's voice detector before it, over the held-out meetings.
Every input is one track of the app or, for `mix`, both tracks added. For each it prints

- `user`: the share of the characters the user said that were written at that time;
- `others`: the same for what the others said. On the microphone track these are words that will be
  in the transcript twice. The row `voice alone`, a microphone that hears only the user, shows how
  many agree by chance;
- `extra`: characters written beyond those, for every hundred the user said.

A character counts when it is in a run of two or more that is in both texts in the same order.
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import numpy as np
import opencc_purepy
from cases import LENGTH_S, NAMES, TUNING, Said, make
from measure import Pcm, SubtractOnly, drop_only, pcm, removed, speech, write_wav

from backend.core.echo import EchoRemover
from backend.core.model import AsrSegment, Span, Track
from backend.core.vad import SileroVad
from backend.engines.crispasr import CrispAsr

WAYS = {
    "speaker-15": ("voice alone", "computer's track", "untouched", "subtract only", "both"),
    "speaker-5": ("untouched", "drop only", "subtract only", "both", "mix"),
    "speaker+5": ("untouched", "drop only", "subtract only", "both", "mix"),
}
MEETINGS = tuple(name for name in NAMES if name not in TUNING)
NEAR_MS = 1000
LENGTH_MS = LENGTH_S * 1000
_SIMPLIFIED = opencc_purepy.OpenCC("t2s")


def plain(text: str) -> str:
    return re.sub(r"[\W_]", "", str(_SIMPLIFIED.convert(text))).casefold()


def agreeing(said: Sequence[Said], written: Sequence[AsrSegment]) -> tuple[int, int]:
    """How many characters of `said` were written at their time, and how many there are."""
    found = total = 0
    for one in said:
        text = plain(one.text)
        near = "".join(
            plain(segment.text)
            for segment in written
            if segment.end_ms > one.start_ms - NEAR_MS and segment.start_ms < one.end_ms + NEAR_MS
        )
        blocks = SequenceMatcher(None, text, near, autojunk=False).get_matching_blocks()
        found += sum(block.size for block in blocks if block.size > 1)
        total += len(text)
    return found, total


@dataclass(frozen=True, slots=True)
class Input:
    condition: str
    way: str
    mine: tuple[Said, ...]
    others: tuple[Said, ...]


def inputs(vad: SileroVad, wav: Path) -> tuple[list[Input], list[Span]]:
    """Writes them all to `wav`, `LENGTH_MS` each, because loading the recogniser takes longer than
    recognising one of them."""
    made: list[Input] = []
    spans: list[Span] = []

    def sounds() -> Iterator[Pcm]:
        for name in MEETINGS:
            for condition, ways in WAYS.items():
                case = make(name, condition)
                mic, system = pcm(case.mic), pcm(case.system)
                clean = removed(EchoRemover(), mic, system)
                both = np.clip(mic.astype(np.int32) + system, -32768, 32767).astype(np.int16)
                tracks = {
                    "voice alone": pcm(case.user),
                    "computer's track": system,
                    "untouched": mic,
                    "drop only": drop_only(mic, clean),
                    "subtract only": removed(SubtractOnly(), mic, system),
                    "both": clean,
                    "mix": both,
                }
                for way in ways:
                    start = len(made) * LENGTH_MS
                    for span in speech(vad, tracks[way]):
                        spans.append(Span(span.start_ms + start, span.end_ms + start))
                    made.append(Input(condition, way, case.mine, case.others))
                    yield tracks[way]

    write_wav(wav, sounds())
    return made, spans


def main() -> None:
    models = Path(sys.argv[1]) / "models"
    vad = SileroVad(models / "silero-vad-onnx-v6.2.3" / "silero_vad.onnx")
    recognizer = CrispAsr(
        next((Path(sys.argv[1]) / "runtimes").glob("crispasr-*/**/crispasr.exe")),
        models / "qwen3-asr-1.7b-q8_0" / "qwen3-asr-1.7b-q8_0.gguf",
        models / "qwen3-forced-aligner-0.6b-q8_0" / "qwen3-forced-aligner-0.6b-q8_0.gguf",
    )
    with TemporaryDirectory() as folder:
        wav = Path(folder) / "all.wav"
        made, spans = inputs(vad, wav)
        minutes = sum(span.end_ms - span.start_ms for span in spans) / 60_000
        print(f"{len(made)} inputs, {minutes:.0f} minutes of speech", flush=True)
        written = recognizer.transcribe(
            wav, spans, Track.MIC, terms=(), progress=lambda _: None, cancel=Event()
        )
    totals: defaultdict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 5)
    for at, one in enumerate(made):
        start = at * LENGTH_MS
        here = [
            AsrSegment(s.start_ms - start, s.end_ms - start, s.text, s.track)
            for s in written
            if start <= s.start_ms < start + LENGTH_MS
        ]
        count = sum(len(plain(s.text)) for s in here)
        numbers = (*agreeing(one.mine, here), *agreeing(one.others, here), count)
        for i, value in enumerate(numbers):
            totals[one.condition, one.way][i] += value
    print(f"{'':30}{'user':>8}{'others':>8}{'extra':>8}")
    for (condition, way), (user, said, doubled, theirs, count) in totals.items():
        extra = (count - user - doubled) / said
        shown = f"{condition:12} {way:17}"
        print(f"{shown}{user / said:8.1%}{doubled / theirs:8.1%}{extra:8.1%}")


if __name__ == "__main__":
    main()
