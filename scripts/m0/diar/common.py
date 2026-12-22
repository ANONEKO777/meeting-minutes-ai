"""Shapes, files and scores shared by the diarization experiments. Times are milliseconds."""

from __future__ import annotations

import json
import os
import re
import wave
from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

SAMPLE_RATE = 16_000
WORK = Path(os.environ.get("M0_WORK", r"D:\WebProject\meeting-minutes-ai\.work\m0"))
MEETINGS = WORK / "diar" / "meetings"
RUNS = WORK / "diar" / "runs"
MODELS = WORK / "diar" / "models"

Audio = NDArray[np.float32]
Pcm = NDArray[np.int16]


@dataclass(frozen=True, slots=True)
class Turn:
    start: int
    end: int
    speaker: str


@dataclass(frozen=True, slots=True)
class Said(Turn):
    text: str


@dataclass(frozen=True, slots=True)
class Meeting:
    """One recording with its reference. The audio is the `.wav` next to the `.json`."""

    id: str
    corpus: str
    duration: int
    said: tuple[Said, ...]

    @property
    def speakers(self) -> list[str]:
        return sorted({s.speaker for s in self.said})

    @property
    def turns(self) -> list[Turn]:
        return [Turn(s.start, s.end, s.speaker) for s in self.said]

    @property
    def wav(self) -> Path:
        return MEETINGS / self.corpus / f"{self.id}.wav"

    def save(self) -> None:
        target = self.wav.with_suffix(".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(self), ensure_ascii=False), encoding="utf-8")


def load_meetings(corpus: str) -> list[Meeting]:
    meetings: list[Meeting] = []
    for path in sorted((MEETINGS / corpus).glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        said = tuple(Said(**item) for item in raw["said"])
        meetings.append(Meeting(raw["id"], raw["corpus"], raw["duration"], said))
    return meetings


def map_wav(path: Path) -> Pcm:
    """The samples left on disk, so a long meeting costs no memory."""
    with path.open("rb") as file:
        with wave.open(file) as source:
            if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (
                SAMPLE_RATE,
                1,
                2,
            ):
                raise ValueError(f"{path.name} is not 16 kHz mono s16")
            offset, count = file.tell(), source.getnframes()
    return np.memmap(path, "<i2", "r", offset, (count,))


def read_wav(path: Path) -> Audio:
    return as_float(map_wav(path))


def as_float(samples: Pcm) -> Audio:
    return np.asarray(samples / np.float32(32768), dtype=np.float32)


def write_wav(path: Path, audio: Audio) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(SAMPLE_RATE)
        target.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


_INTERVAL = re.compile(r'xmin = ([\d.]+)\s+xmax = ([\d.]+)\s+text = "((?:[^"]|"")*)"', re.MULTILINE)


def read_textgrid(path: Path) -> list[Said]:
    """Every interval with words, in every tier; the tier name is the speaker.

    Marks such as `<%>` stand for noise and unclear speech, not for words.
    """
    said: list[Said] = []
    for tier in re.split(r"item \[\d+\]:", path.read_text(encoding="utf-8-sig"))[1:]:
        name = re.search(r'name = "([^"]*)"', tier)
        if name is None:
            raise ValueError(f"{path.name}: a tier without a name")
        for start, end, text in _INTERVAL.findall(tier):
            words = re.sub(r"<[^>]*>", "", text).strip()
            if words:
                times = round(float(start) * 1000), round(float(end) * 1000)
                said.append(Said(*times, name.group(1), words))
    return sorted(said, key=lambda s: (s.start, s.end))


def best_mapping(
    weight: Mapping[tuple[str, str], float], refs: Sequence[str], hyps: Sequence[str]
) -> dict[str, str]:
    """The one-to-one map from hypothesis to reference speaker with the largest total weight.

    Exact, by dynamic programming over the set of reference speakers already used, which is small.
    """
    best: dict[int, tuple[float, dict[str, str]]] = {0: (0.0, {})}
    for hyp in hyps:
        updated = dict(best)
        for used, (total, mapping) in best.items():
            for index, ref in enumerate(refs):
                gain = weight.get((ref, hyp), 0.0)
                if used >> index & 1 or gain <= 0:
                    continue
                key = used | 1 << index
                if key not in updated or updated[key][0] < total + gain:
                    updated[key] = (total + gain, {**mapping, hyp: ref})
        best = updated
    return max(best.values(), key=lambda entry: entry[0])[1]


@dataclass(frozen=True, slots=True)
class Der:
    """Speaker time in milliseconds. `total` is reference speaker time that was scored."""

    total: int = 0
    missed: int = 0
    false_alarm: int = 0
    confusion: int = 0

    def __add__(self, other: Der) -> Der:
        return Der(
            self.total + other.total,
            self.missed + other.missed,
            self.false_alarm + other.false_alarm,
            self.confusion + other.confusion,
        )

    @property
    def rate(self) -> float:
        return (self.missed + self.false_alarm + self.confusion) / self.total

    def percent(self) -> dict[str, float]:
        parts = (self.missed, self.false_alarm, self.confusion)
        names = ("missed", "false_alarm", "confusion")
        return {"der": 100 * self.rate} | {
            name: 100 * part / self.total for name, part in zip(names, parts, strict=True)
        }


def merged(turns: Iterable[Turn]) -> list[Turn]:
    """The same activity with touching or overlapping turns of one speaker joined."""
    by_speaker: dict[str, list[Turn]] = defaultdict(list)
    for turn in sorted(turns, key=lambda t: t.start):
        row = by_speaker[turn.speaker]
        if row and turn.start <= row[-1].end:
            row[-1] = Turn(row[-1].start, max(row[-1].end, turn.end), turn.speaker)
        else:
            row.append(Turn(turn.start, turn.end, turn.speaker))
    return sorted((t for row in by_speaker.values() for t in row), key=lambda t: t.start)


def _grid(turns: Iterable[Turn], names: Sequence[str], frames: int, step: int) -> NDArray[np.bool_]:
    grid = np.zeros((len(names), frames), dtype=np.bool_)
    index = {name: i for i, name in enumerate(names)}
    for turn in turns:
        grid[index[turn.speaker], round(turn.start / step) : round(turn.end / step)] = True
    return grid


def score_der(
    ref: Sequence[Turn],
    hyp: Sequence[Turn],
    duration: int,
    *,
    collar: int,
    overlap: bool,
    step: int = 10,
) -> tuple[Der, dict[str, str]]:
    """Diarization error on a 10 ms grid, and the speaker map it used.

    `collar` is left unscored on each side of every reference boundary. Without `overlap`, moments
    where the reference has two or more speakers are left out.
    """
    refs = sorted({t.speaker for t in ref})
    hyps = sorted({t.speaker for t in hyp})
    frames = max(duration, *(t.end for t in ref), *(t.end for t in hyp), 0) // step + 1
    ref_grid = _grid(ref, refs, frames, step)
    hyp_grid = _grid(hyp, hyps, frames, step)
    scored = np.ones(frames, dtype=np.bool_)
    if collar:
        width = collar // step
        for turn in merged(ref):
            for edge in (round(turn.start / step), round(turn.end / step)):
                scored[max(0, edge - width) : edge + width] = False
    if not overlap:
        scored &= ref_grid.sum(0) < 2
    ref_grid, hyp_grid = ref_grid[:, scored], hyp_grid[:, scored]
    together = ref_grid.astype(np.float32) @ hyp_grid.astype(np.float32).T
    mapping = best_mapping(
        {(r, h): float(together[i, j]) for i, r in enumerate(refs) for j, h in enumerate(hyps)},
        refs,
        hyps,
    )
    correct = sum(together[refs.index(r), hyps.index(h)] for h, r in mapping.items())
    n_ref, n_hyp = ref_grid.sum(0), hyp_grid.sum(0)
    missed = int(np.maximum(n_ref - n_hyp, 0).sum())
    false_alarm = int(np.maximum(n_hyp - n_ref, 0).sum())
    confusion = int(np.minimum(n_ref, n_hyp).sum()) - int(correct)
    total = int(n_ref.sum())
    return Der(total * step, missed * step, false_alarm * step, confusion * step), mapping


def turn_corrections(
    ref: Sequence[Turn], hyp: Sequence[Turn], mapping: Mapping[str, str], duration: int
) -> tuple[int, int, int, int]:
    """Lines a transcript would show, lines to reassign, those of them over 1 s, and lines to split.

    A line is one speaker's turns with pauses under 1 s. A moment is wrong when somebody talks in
    the reference and the line's speaker does not. Edges of 250 ms are forgiven. A line is
    reassigned when more than half of its speech is wrong, and split when it is right but holds 1 s
    or more of somebody else.
    """
    names = sorted({t.speaker for t in ref})
    loose = [Turn(max(0, t.start - 250), t.end + 250, t.speaker) for t in ref]
    frames = max(duration, *(t.end for t in ref), *(t.end for t in hyp), 0) // 10 + 30
    talking: NDArray[np.bool_] = np.any(_grid(ref, names, frames, 10), axis=0)
    near = _grid(loose, names, frames, 10)
    lines: dict[str, list[Turn]] = defaultdict(list)
    for turn in sorted(hyp, key=lambda t: t.start):
        row = lines[turn.speaker]
        if row and turn.start - row[-1].end < 1000:
            row[-1] = Turn(row[-1].start, max(row[-1].end, turn.end), turn.speaker)
        else:
            row.append(turn)
    total = reassign = long = split = 0
    for line in (line for row in lines.values() for line in row if line.end - line.start >= 300):
        part = slice(line.start // 10, line.end // 10)
        speech = talking[part]
        name = mapping.get(line.speaker)
        right = near[names.index(name), part] if name else np.zeros_like(speech)
        wrong = speech & ~right
        total += 1
        if 2 * wrong.sum() > speech.sum():
            reassign += 1
            long += line.end - line.start >= 1000
        else:
            edges = np.flatnonzero(np.diff(np.pad(wrong.astype(np.int8), 1))).reshape(-1, 2)
            split += bool(len(edges) and (edges[:, 1] - edges[:, 0]).max() >= 100)
    return total, reassign, long, split


def edit_distance(ref: Sequence[Hashable], hyp: Sequence[Hashable]) -> int:
    """Levenshtein distance, one numpy row at a time."""
    if not ref or not hyp:
        return max(len(ref), len(hyp))
    codes: dict[Hashable, int] = {}
    a = np.array([codes.setdefault(x, len(codes)) for x in ref])
    b = np.array([codes.setdefault(x, len(codes)) for x in hyp])
    offsets = np.arange(len(b) + 1)
    row = offsets.copy()
    for i, x in enumerate(a, 1):
        candidate = np.empty_like(row)
        candidate[0] = i
        candidate[1:] = np.minimum(row[1:] + 1, row[:-1] + (b != x))
        row = np.minimum.accumulate(candidate - offsets) + offsets
    return int(row[-1])
