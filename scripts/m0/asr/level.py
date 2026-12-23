"""How much speech the VAD keeps of quiet recordings, and how much it hears where nobody speaks.

    python scripts/model_slot.py --need-gb 1 -- uv run python scripts/m0/asr/level.py probs
    uv run python scripts/m0/asr/level.py judge

`probs` runs silero-vad over every recording at each step of `LADDER`, and the score of the app,
and keeps what they say. `judge` needs no model: it compares ways to choose the level by that. The
recordings are the windows of `prepare.py` at the level they were recorded with, which `prepare.py`
itself raises.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from chunks import CONTEXT, FRAME_MS, WINDOW, session
from common import DATA, OUT, SAMPLE_RATE, Said, Samples, Window, load_windows, write_wav
from numpy.typing import NDArray
from prepare import decode, read_textgrid

from backend.core.vad import speech_score, speech_spans
from backend.live.segmenter import Segmenter

LADDER = (0, 6, 12, 18, 24, 30, 36)
FRAMES = 600_000 // FRAME_MS
KEPT = OUT / "level"

Floats = NDArray[np.float32]


@dataclass(frozen=True, slots=True)
class Recording:
    name: str
    samples: Samples
    said: tuple[Said, ...]
    """What the person or people of this recording said."""
    near: tuple[Said, ...] = ()
    """What others said close by, who are not to be heard as the owner of the microphone."""


def gained(samples: NDArray[Any], db: float) -> Samples:
    return np.clip(np.rint(samples * 10 ** (db / 20)), -32768, 32767).astype(np.int16)


def far_wav(window: Window) -> Path:
    if window.corpus == "aishell4":
        return next((DATA / "aishell4").rglob(f"wav/{window.id}.*"))
    return next((DATA / "alimeeting").rglob(f"Eval_Ali_far/audio_dir/{window.id}*.wav"))


def meetings() -> list[Recording]:
    out: list[Recording] = []
    for window in load_windows(["alimeeting", "aishell4"]):
        begin, end = window.session_start_ms, window.session_start_ms + window.duration_ms
        name = "ali" if window.corpus == "alimeeting" else "aishell"
        far = decode(far_wav(window), begin, end)
        out.append(Recording(f"{name} far {window.id}", far, window.said))
        if "mix" in window.kinds:
            out += headsets(window, DATA / "alimeeting" / "Eval_Ali")
    return out


def recorded_wav(window: Window, kind: str) -> Path:
    """The input of `prepare.py` before that raises it."""
    wav = OUT / "recorded" / f"{window.id}.{kind}.wav"
    if not wav.exists():
        wav.parent.mkdir(parents=True, exist_ok=True)
        if kind == "mix":
            samples = headsets(window, DATA / "alimeeting" / "Eval_Ali")[-1].samples
        else:
            begin = window.session_start_ms
            samples = decode(far_wav(window), begin, begin + window.duration_ms)
        write_wav(wav, samples)
    return wav


def headsets(window: Window, ali: Path) -> list[Recording]:
    begin, end = window.session_start_ms, window.session_start_ms + window.duration_ms
    own: list[Recording] = []
    for wav in sorted(ali.rglob(f"Eval_Ali_near/audio_dir/{window.id}*.wav")):
        grid = next(ali.rglob(f"{wav.stem}.TextGrid"))
        said = tuple(
            Said(s.speaker, s.start_ms - begin, s.end_ms - begin, s.text)
            for s in read_textgrid(grid, wav.stem.split("_")[-1])
            if s.start_ms >= begin and s.end_ms <= end
        )
        others = tuple(s for s in window.said if s.speaker != wav.stem.split("_")[-1])
        name = f"headset {window.id} {wav.stem[-4:]}"
        own.append(Recording(name, decode(wav, begin, end), said, others))
    length = min(len(r.samples) for r in own)
    summed = np.sum([r.samples[:length].astype(np.int32) for r in own], axis=0)
    peak = int(np.abs(summed).max())
    mixed = (summed * min(1.0, 32000 / peak)).astype(np.int16)
    return [*own, Recording(f"mix {window.id}", mixed, window.said)]


def uneven(recordings: Sequence[Recording]) -> list[Recording]:
    """Every meeting of headsets with its first speaker 20 dB quieter than the others, whose own
    headset picks the others up too, so it is silenced where its owner says nothing."""
    out: list[Recording] = []
    for mix in [r for r in recordings if r.name.startswith("mix")]:
        own = [r for r in recordings if r.name.startswith(f"headset {mix.name.split()[1]}")]
        length = min(len(r.samples) for r in own)
        total = np.zeros(length)
        for index, one in enumerate(own):
            open_at = np.zeros(length, dtype=bool)
            for s in one.said:
                open_at[max(0, s.start_ms - 100) * 16 : (s.end_ms + 100) * 16] = True
            total += one.samples[:length] * open_at * (0.1 if index == 0 else 1.0)
        rng = np.random.default_rng(1)
        total += rng.normal(0, 10, length)
        quiet = own[0]
        out.append(Recording(f"uneven {quiet.name[8:]}", gained(total, 0), quiet.said, quiet.near))
    return out


def noises(recordings: Sequence[Recording]) -> list[Recording]:
    """Rooms where nobody speaks: the gaps of the far recordings, and made sounds."""
    length = FRAMES * WINDOW
    rng = np.random.default_rng(7)
    out: list[Recording] = []
    for r in recordings:
        if " far " not in r.name:
            continue
        talking = np.zeros(len(r.samples), dtype=bool)
        for s in r.said:
            talking[max(0, s.start_ms - 300) * 16 : (s.end_ms + 300) * 16] = True
        gaps = r.samples[~talking]
        if len(gaps) >= 20 * SAMPLE_RATE:
            out.append(Recording(f"room of {r.name}", gaps, ()))
    white = rng.normal(0, 1, length)
    out.append(Recording("silence", np.zeros(length, dtype=np.int16), ()))
    out.append(Recording("dither", rng.integers(-1, 2, length).astype(np.int16), ()))
    for db in (-70, -55, -40):
        level = 32768 * 10 ** (db / 20)
        out.append(Recording(f"white {db}", gained(white * level, 0), ()))
        spectrum = np.fft.rfft(white)
        spectrum[1:] /= np.sqrt(np.arange(1, len(spectrum)))
        pink = np.fft.irfft(spectrum, length)
        out.append(Recording(f"pink {db}", gained(pink / pink.std() * level, 0), ()))
    at = np.arange(length) / SAMPLE_RATE
    hum = sum(np.sin(2 * np.pi * 60 * k * at) / k for k in (1, 2, 3, 5))
    out.append(Recording("hum", gained(hum * 60 + white * 6, 0), ()))
    keys = white * 6
    for start in rng.integers(0, length - 800, 1500):
        burst = rng.normal(0, 1, 800) * np.exp(-np.arange(800) / 120)
        keys[start : start + 800] += burst * rng.uniform(100, 1500)
    out.append(Recording("typing", gained(keys, 0), ()))
    doors = white * 6
    for start in range(20 * SAMPLE_RATE, length - SAMPLE_RATE, 40 * SAMPLE_RATE):
        doors[start : start + 8000] += rng.normal(0, 9000, 8000) * np.exp(-np.arange(8000) / 1500)
    out.append(Recording("doors", gained(doors, 0), ()))
    return out


def everything() -> list[Recording]:
    found = meetings()
    found += uneven(found)
    return found + noises(found)


def scores(batch: NDArray[np.int16]) -> Floats:
    """One row of speech scores for each row of samples."""
    count = batch.shape[1] // WINDOW
    state = np.zeros((2, len(batch), 128), dtype=np.float32)
    rate = np.array(SAMPLE_RATE, dtype=np.int64)
    before = np.zeros((len(batch), CONTEXT), dtype=np.float32)
    out = np.zeros((len(batch), count), dtype=np.float32)
    for i in range(count):
        frame = batch[:, i * WINDOW : (i + 1) * WINDOW].astype(np.float32) / 32768
        row = {"input": np.concatenate([before, frame], axis=1), "state": state, "sr": rate}
        probs, state = session().run(None, row)
        out[:, i] = probs[:, 0]
        before = frame[:, -CONTEXT:]
    return out


def app_scores(samples: Samples) -> Floats:
    score = speech_score(session())
    frames = samples.astype(np.float32).reshape(-1, WINDOW) / 32768
    return np.array([score(frame, np.zeros_like(frame)) for frame in frames], dtype=np.float32)


def keep_scores() -> None:
    KEPT.mkdir(parents=True, exist_ok=True)
    recordings = everything()
    for first in range(0, len(recordings), 4):
        group = recordings[first : first + 4]
        longest = max(len(r.samples) for r in group) // WINDOW * WINDOW + WINDOW
        rows = [
            np.pad(gained(r.samples, db), (0, longest - len(r.samples)))
            for r in group
            for db in LADDER
        ]
        found = scores(np.stack(rows)).reshape(len(group), len(LADDER), -1)
        for r, row in zip(group, found, strict=True):
            frames = len(r.samples) // WINDOW
            samples = r.samples[: frames * WINDOW].reshape(-1, WINDOW).astype(np.float64)
            np.savez(
                KEPT / f"{r.name}.npz",
                probs=row[:, :frames],
                app=app_scores(r.samples[: frames * WINDOW]),
                rms=np.sqrt((samples**2).mean(axis=1)).astype(np.float32) / 32768,
                said=np.array([(s.start_ms, s.end_ms) for s in r.said]).reshape(-1, 2),
                near=np.array([(s.start_ms, s.end_ms) for s in r.near]).reshape(-1, 2),
            )
        print(f"{first + len(group)} of {len(recordings)}", flush=True)


Kept = dict[str, NDArray[Any]]
Marks = NDArray[np.bool_]


def raised(kept: Kept, db: float) -> Floats:
    return kept["probs"][round(min(db, LADDER[-1]) / 6)]


def prepared(kept: Kept) -> Floats:
    """The rule of `prepare.py`: loud frames to -20 dBFS."""
    loud = 20 * np.log10(max(1e-4, float(np.percentile(kept["rms"], 95))))
    return raised(kept, max(0.0, -20 - loud))


def marked(times: Iterable[Sequence[int]], frames: int, wider_ms: int = 0) -> Marks:
    marks = np.zeros(frames, dtype=bool)
    for start, end in times:
        marks[max(0, start - wider_ms) // FRAME_MS : (end + wider_ms) // FRAME_MS + 1] = True
    return marks


def whole_file(probs: Floats) -> Marks:
    spans = speech_spans(probs, len(probs) * FRAME_MS)
    return marked([(s.start_ms, s.end_ms) for s in spans], len(probs))


def live(probs: Floats) -> Marks:
    """By the live captions, which cut in their own way. They never see the samples here."""
    following = iter(probs.tolist())

    def score(_frame: Floats, _played: Floats) -> float:
        return next(following)

    segmenter = Segmenter(score)
    said = segmenter.feed(np.zeros(len(probs) * WINDOW, dtype=np.int16)) + segmenter.flush()
    return marked([(s.start_ms, s.end_ms) for s in said if s.final], len(probs))


RULES: dict[str, Callable[[Kept], Marks]] = {
    "原音量": lambda kept: whole_file(raised(kept, 0)),
    "一個音量給整段錄音（第 95 百分位到 -20 dBFS）": lambda kept: whole_file(prepared(kept)),
    "一律加 24 dB": lambda kept: whole_file(raised(kept, 24)),
    "一律加 36 dB": lambda kept: whole_file(raised(kept, 36)),
    "0、12、24 dB 取最高分，不設上限": lambda kept: whole_file(
        kept["probs"][[0, 2, 4]].max(axis=0)
    ),
    "App：0、12、24 dB 取最高分，-10 dBFS 以上不算": lambda kept: whole_file(kept["app"]),
    "即時字幕，原音量": lambda kept: live(raised(kept, 0)),
    "即時字幕，App": lambda kept: live(kept["app"]),
}


def judged(kept: Kept, heard: Marks, group: str) -> tuple[int, int, int, int]:
    """Frames of speech heard, frames of speech, and the same two for frames that hold none. For
    the quiet person only what no other talks over is speech. For a headset the frames without
    speech are those where only others speak."""
    frames = len(heard)
    said, others = marked(kept["said"], frames), marked(kept["near"], frames)
    about = marked(kept["said"], frames, 300)
    if group == "headset":
        silent = others & ~about
    else:
        silent = ~(about | marked(kept["near"], frames, 300))
        said &= ~others
    return (
        int((heard & said).sum()),
        int(said.sum()),
        int((heard & silent).sum()),
        int(silent.sum()),
    )


GROUPS = {
    "AliMeeting 遠場": "ali far",
    "AISHELL-4 遠場": "aishell far",
    "AliMeeting 頭戴混音": "mix",
    "低 20 dB 的那個人": "uneven",
    "單一頭戴（誤判＝別人的聲音）": "headset",
    "沒人說話的空檔": "room",
    "造出來的雜音": ("silence", "dither", "white", "pink", "hum", "typing", "doors"),
}


def judge() -> list[str]:
    """A markdown table: speech kept over all and in the worst recording, and how much of the time
    without speech counts as speech."""
    lines = [f"| 音量 | {' | '.join(GROUPS)} |", "|" + " --- |" * (len(GROUPS) + 1)]
    for rule, heard_by in RULES.items():
        cells: list[str] = []
        for starts in GROUPS.values():
            counts: list[tuple[int, int, int, int]] = []
            for path in sorted(KEPT.glob("*.npz")):
                if path.name.startswith(starts):
                    kept: Kept = dict(np.load(path))
                    counts.append(judged(kept, heard_by(kept), str(starts)))
            heard, said, wrong, silent = (sum(c) for c in zip(*counts, strict=True))
            worst = min((c[0] / c[1] for c in counts if c[1]), default=0.0)
            speech = f"{heard / said:.0%}（最差 {worst:.0%}）、" if said else ""
            cells.append(
                "—" if starts == "uneven" and not said else f"{speech}誤 {wrong / silent:.0%}"
            )
        lines.append(f"| {rule} | {' | '.join(cells)} |")
    return lines


if __name__ == "__main__":
    if sys.argv[1:] == ["judge"]:
        print("\n".join(judge()))
    else:
        keep_scores()
