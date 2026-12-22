"""Recognition with word times, and the cuts made before it.

`qwen` is Qwen3-ASR with its aligner through CrispASR. `whisper` is large-v3-turbo through
whisper.cpp, with times from cross-attention (DTW). It needs 0.5 GB of host memory, not 2.7 GB.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from common import WORK, Audio, Turn, write_wav
from ort_model import open_model

CACHE = Path(r"D:\WebProject\speech-subtitle-ai\.work\models-cache")
CRISPASR = (
    CACHE / "runtimes" / "crispasr-v0.8.49-win-cuda" / "crispasr-windows-x86_64-cuda"
) / "crispasr.exe"
ASR = CACHE / "models" / "qwen3-asr-1.7b-q8_0" / "qwen3-asr-1.7b-q8_0.gguf"
ALIGNER = (
    CACHE / "models" / "qwen3-forced-aligner-0.6b-q8_0" / "qwen3-forced-aligner-0.6b-q8_0.gguf"
)
WHISPER = CACHE / "runtimes" / "whispercpp-b5454-win-cuda12.4" / "Release" / "whisper-cli.exe"
TURBO = CACHE / "models" / "whisper-large-v3-turbo" / "ggml-large-v3-turbo.bin"
VAD = CACHE / "models" / "silero-vad-onnx-v6.2.3" / "silero_vad.onnx"
FRAME = 512
LONGEST = 28_000


@dataclass(frozen=True, slots=True)
class Word:
    start: int
    end: int
    text: str
    piece: int
    """Which cut it came from."""


def speech(audio: Audio) -> list[tuple[int, int]]:
    """Stretches of speech in milliseconds, with pauses under 300 ms filled and 150 ms of edge."""
    session = open_model(VAD, 1)
    count = -(-len(audio) // FRAME)
    padded = np.zeros(64 + count * FRAME, dtype=np.float32)
    padded[64 : 64 + len(audio)] = audio
    state = np.zeros((2, 1, 128), dtype=np.float32)
    runs: list[list[int]] = []
    talking = False
    for i in range(count):
        window = padded[i * FRAME : (i + 1) * FRAME + 64][None]
        feed = {"input": window, "state": state, "sr": np.array(16000, dtype=np.int64)}
        prob, state = session(feed)
        now = bool(prob[0, 0] >= (0.35 if talking else 0.5))
        if now and not talking:
            if runs and i * 32 - runs[-1][1] < 300:
                runs[-1][1] = i * 32
            else:
                runs.append([i * 32, i * 32])
        if now:
            runs[-1][1] = (i + 1) * 32
        talking = now
    last = len(audio) // 16
    return [(max(0, a - 150), min(last, b + 150)) for a, b in runs if b - a >= 250]


def packed(stretches: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Neighbouring stretches joined up to `LONGEST`; a pause of 3 s always cuts."""
    cuts: list[tuple[int, int]] = []
    for start, end in stretches:
        if cuts and end - cuts[-1][0] <= LONGEST and start - cuts[-1][1] < 3000:
            cuts[-1] = (cuts[-1][0], max(end, cuts[-1][1]))
        else:
            cuts.append((start, end))
    return [piece for cut in cuts for piece in divided(*cut)]


def divided(start: int, end: int) -> list[tuple[int, int]]:
    parts = -(-(end - start) // LONGEST)
    edges = [start + (end - start) * i // parts for i in range(parts + 1)]
    return list(zip(edges, edges[1:], strict=False))


def _command(engine: str, names: Sequence[str]) -> list[str]:
    if engine == "whisper":
        line = [str(WHISPER), "-m", str(TURBO), "-l", "zh", "-ojf"]
        line += ["-nfa", "-dtw", "large.v3.turbo"]
    else:
        line = [str(CRISPASR), "--backend", "qwen3", "-m", str(ASR), "-l", "zh", "-ojf"]
        line += ["-am", str(ALIGNER)]
    line += [part for name in names for part in ("-of", name)]
    return line + [part for name in names for part in ("-f", f"{name}.wav")]


def _characters(tokens: Sequence[dict[str, Any]]) -> list[tuple[int, int, str]]:
    """Whisper tokens can hold part of a character, which then takes the time of its first byte."""
    data = b""
    times: list[int] = []
    for token in tokens:
        piece = token["text"].encode("utf-8", errors="surrogateescape")
        if not piece.startswith(b"[_"):
            data += piece
            times += [token["t_dtw"] * 10] * len(piece)
    found: list[tuple[int, int, str]] = []
    at = 0
    for char in data.decode("utf-8", errors="ignore"):
        size = len(char.encode())
        if char.strip() and at < len(times):
            found.append((max(0, times[at] - 100), times[at] + 100, char))
        at += size
    return found


def _words(engine: str, item: dict[str, Any]) -> list[tuple[int, int, str]]:
    if engine == "whisper":
        return _characters(item["tokens"])
    timed = item.get("words") or [item]
    return [(w["offsets"]["from"], w["offsets"]["to"], w["text"].strip()) for w in timed]


def recognise(engine: str, audio: Audio, cuts: Sequence[tuple[int, int]]) -> list[Word]:
    words: list[Word] = []
    with tempfile.TemporaryDirectory(prefix="asr-", dir=WORK / "diar") as raw:
        folder = Path(raw)
        names = [f"c{i:05d}" for i in range(len(cuts))]
        for name, (start, end) in zip(names, cuts, strict=True):
            write_wav(folder / f"{name}.wav", audio[start * 16 : end * 16])
        for first in range(0, len(names), 600):
            with (folder / "log.txt").open("wb") as log:
                line = _command(engine, names[first : first + 600])
                subprocess.run(line, cwd=folder, stdout=log, stderr=log, check=True)
        for index, (name, (start, _)) in enumerate(zip(names, cuts, strict=True)):
            text = (folder / f"{name}.json").read_bytes().decode("utf-8", errors="surrogateescape")
            for item in json.loads(text)["transcription"]:
                words += [
                    Word(start + a, start + b, word, index)
                    for a, b, word in _words(engine, item)
                    if word
                ]
    return words


def turn_cuts(turns: Sequence[Turn]) -> list[tuple[int, int, str]]:
    """What to recognise when the speaker changes are cut first.

    Turns of one speaker less than 1 s apart are joined when nobody else speaks between them. Each
    cut gets 100 ms of edge, and nothing under 300 ms is sent.
    """
    joined: list[Turn] = []
    for turn in sorted(turns, key=lambda t: t.start):
        last = joined[-1] if joined else None
        if last and last.speaker == turn.speaker and turn.start - last.end < 1000:
            joined[-1] = Turn(last.start, max(last.end, turn.end), last.speaker)
        else:
            joined.append(turn)
    return [
        (max(0, a - 100), b + 100, turn.speaker)
        for turn in joined
        if turn.end - turn.start >= 300
        for a, b in divided(turn.start, turn.end)
    ]


_DIGIT = str.maketrans("0123456789", "零一二三四五六七八九")


def plain(text: str) -> str:
    """Letters and characters only, so punctuation and digit style do not count as errors."""
    return re.sub(r"[\W_]+", "", text.lower().translate(_DIGIT))
