"""Whether fewer words are written twice, and whether the user's own words survive.

    model_slot.py --need-gb 3 -- python scripts/m0/echo/recognise.py <models-cache> [meetings]

Runs the app's recogniser, with the app's voice detector before it, over the
held-out meetings, or the first few of them. Every input is the microphone track in one of the ways
of `measure.py`. For each it prints

- `user`: the share of the characters the user said that were written at that time;
- `others`: the same for what the others said. On the microphone track these are words that will be
  in the transcript twice. The row `voice alone`, a microphone that hears only the user, shows how
  many agree by chance;
- `extra`: characters written beyond those, for every minute of the recording.

A character counts when it is in a run of two or more that is in both texts in the same order.
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import numpy as np
import opencc_purepy
from cases import COPIES, LENGTH_S, NAMES, QUIET, RATE, TUNING, Said, make
from measure import Pcm, pcm, speech, ways, write_wav

from backend.core.model import AsrSegment, Span, Track
from backend.core.vad import SileroVad
from backend.engines.crispasr import CrispAsr

ALONE = "voice alone"
WAYS = (ALONE, "untouched", "filter", "full")
DELAY_MS = {
    **{(-15, True): 10, (-5, True): 50, (5, True): 250},
    **{(-15, False): 50, (-5, False): 250, (5, False): 10},
}
"""One delay for each loudness and noise, so that each delay is heard with both noises."""
CHOSEN = {
    **{one: one for one in ("headset", "speaker-15", "speaker-5", "speaker+5", "switched-on")},
    **{
        name: f"{quiet.user} {quiet.db:+} {'noise' if quiet.noise else 'still'}"
        for name, quiet in QUIET.items()
        if quiet.delay_ms == DELAY_MS[quiet.db, quiet.noise]
    },
    **dict.fromkeys(COPIES, "copy"),
}
"""The condition, and the row of the table that it is added to."""
WITH_ALONE = [one for one, row in CHOSEN.items() if row in ("speaker-5", "seldom -5 noise")]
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
    row: str
    way: str
    mine: tuple[Said, ...]
    others: tuple[Said, ...]


def heard(job: tuple[Path, str, str]) -> list[tuple[Input, Pcm, list[Span]]]:
    """One meeting in one condition, in each of `WAYS`, with where the speech is."""
    model, name, condition = job
    vad = SileroVad(model)
    case = make(name, condition)
    tracks = ways(pcm(case.mic), pcm(case.system))
    if condition in WITH_ALONE:
        tracks[ALONE] = pcm(case.user)
    return [
        (Input(CHOSEN[condition], way, case.mine, case.others), tracks[way], speech(vad, sound))
        for way, sound in tracks.items()
        if way in WAYS
    ]


def inputs(model: Path, wav: Path, meetings: Sequence[str]) -> tuple[list[Input], list[Span]]:
    """Writes them all to `wav`, `LENGTH_MS` each, because loading the recogniser takes longer than
    recognising one of them."""
    made: list[Input] = []
    spans: list[Span] = []
    jobs = [(model, name, condition) for name in meetings for condition in CHOSEN]

    def sounds() -> Iterator[Pcm]:
        with ProcessPoolExecutor(8) as pool:
            for one, sound, found in (part for parts in pool.map(heard, jobs) for part in parts):
                start = len(made) * LENGTH_MS
                spans.extend(Span(s.start_ms + start, s.end_ms + start) for s in found)
                made.append(one)
                yield np.pad(sound, (0, LENGTH_S * RATE - len(sound)))

    write_wav(wav, sounds())
    return made, spans


def main() -> None:
    models = Path(sys.argv[1]) / "models"
    vad = models / "silero-vad-onnx-v6.2.3" / "silero_vad.onnx"
    recognizer = CrispAsr(
        next((Path(sys.argv[1]) / "runtimes").glob("crispasr-*/**/crispasr.exe")),
        models / "qwen3-asr-1.7b-q8_0" / "qwen3-asr-1.7b-q8_0.gguf",
        models / "qwen3-forced-aligner-0.6b-q8_0" / "qwen3-forced-aligner-0.6b-q8_0.gguf",
    )
    with TemporaryDirectory() as folder:
        wav = Path(folder) / "all.wav"
        made, spans = inputs(vad, wav, MEETINGS[: int(sys.argv[2]) if len(sys.argv) > 2 else None])
        minutes = sum(span.end_ms - span.start_ms for span in spans) / 60_000
        print(f"{len(made)} inputs, {minutes:.0f} minutes of speech", flush=True)
        written = recognizer.transcribe(
            wav, spans, Track.MIC, terms=(), progress=lambda _: None, cancel=Event()
        )
    totals: defaultdict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 6)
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
            totals[one.row, one.way][i] += value
        totals[one.row, one.way][5] += LENGTH_S // 60

    def share(part: int, whole: int) -> str:
        return f"{part / whole:8.1%}" if whole else f"{'-':>8}"

    print(f"{'':30}{'user':>8}{'others':>8}{'extra':>8}")
    for (row, way), (user, said, doubled, theirs, count, minutes) in totals.items():
        extra = (count - user - doubled) / minutes
        print(f"{row:18} {way:11}{share(user, said)}{share(doubled, theirs)}{extra:8.1f}")


if __name__ == "__main__":
    main()
