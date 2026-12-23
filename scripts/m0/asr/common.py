"""Paths, shapes and file helpers of the speech recogniser measurement (`docs/m0/asr.md`).

Raw data and results live in `<main checkout>/.work/m0`, never in git. `M0_WORK` names another
folder and `M0_DATA` one for the meetings alone. `M0_ENGINES` names the folder that holds `models/`
and `runtimes/`.
"""

from __future__ import annotations

import json
import os
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

SAMPLE_RATE = 16_000
_ROOT = Path(__file__).resolve().parents[3]
MAIN = _ROOT.parents[1] if _ROOT.parent.name == ".worktrees" else _ROOT
WORK = Path(os.environ.get("M0_WORK") or MAIN / ".work" / "m0")
DATA = Path(os.environ.get("M0_DATA") or WORK / "data")
ENGINES = Path(
    os.environ.get("M0_ENGINES") or MAIN.parent / "speech-subtitle-ai" / ".work" / "models-cache"
)
OUT = WORK / "asr"
INPUTS = OUT / "inputs"
RUNS = OUT / "runs"
TERMS = OUT / "terms.json"
MORE = 10
"""Exit code of a measuring script that kept some results and has others left."""

Samples = NDArray[np.int16]


@dataclass(frozen=True, slots=True)
class Said:
    """One utterance of the reference, in ms from the start of its window."""

    speaker: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class Window:
    """A stretch of one meeting. Its audio is `<id>.<kind>.wav` for each kind."""

    id: str
    corpus: str
    kinds: tuple[str, ...]
    session_start_ms: int
    duration_ms: int
    said: tuple[Said, ...]


@dataclass(frozen=True, slots=True)
class Timed:
    """Text and when an engine says it was spoken, in ms from the start of the window."""

    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class Heard:
    """One segment an engine gave. `words` is empty when the engine gave no finer times."""

    start_ms: int
    end_ms: int
    text: str
    words: tuple[Timed, ...]


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    partial.replace(path)


def read_wav(path: Path) -> Samples:
    with wave.open(str(path), "rb") as reader:
        if (reader.getnchannels(), reader.getframerate(), reader.getsampwidth()) != (
            1,
            SAMPLE_RATE,
            2,
        ):
            raise ValueError(f"{path} is not 16 kHz mono 16-bit")
        return np.frombuffer(reader.readframes(reader.getnframes()), dtype="<i2").astype(np.int16)


def write_wav(path: Path, samples: Samples) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(SAMPLE_RATE)
        writer.writeframes(samples.astype("<i2").tobytes())


def save_window(window: Window) -> None:
    write_json(INPUTS / f"{window.id}.json", asdict(window))


def load_windows(corpora: Sequence[str] = ()) -> list[Window]:
    windows: list[Window] = []
    for path in sorted(INPUTS.glob("*.json")):
        raw: dict[str, Any] = read_json(path)
        if corpora and raw["corpus"] not in corpora:
            continue
        said = tuple(Said(**item) for item in raw["said"])
        fields: dict[str, Any] = {**raw, "kinds": tuple(raw["kinds"]), "said": said}
        windows.append(Window(**fields))
    return windows


def input_wav(window: Window, kind: str) -> Path:
    return INPUTS / f"{window.id}.{kind}.wav"


def save_run(name: str, value: dict[str, Any], heard: dict[str, list[Heard]]) -> None:
    items = {key: [asdict(h) for h in segments] for key, segments in heard.items()}
    write_json(RUNS / f"{name}.json", {**value, "heard": items})


def load_heard(name: str) -> dict[str, list[Heard]]:
    raw: dict[str, list[dict[str, Any]]] = read_json(RUNS / f"{name}.json")["heard"]
    return {key: [_heard(item) for item in segments] for key, segments in raw.items()}


def _heard(item: dict[str, Any]) -> Heard:
    fields: dict[str, Any] = {**item, "words": tuple(Timed(**w) for w in item["words"])}
    return Heard(**fields)
