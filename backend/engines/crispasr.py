"""Qwen3-ASR through CrispASR, then the forced aligner that gives each character its time."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from backend.core import clauses
from backend.core.errors import AppError
from backend.engines.chunks import join
from backend.engines.program import Desk, Heard, Piece, Progress, SpeechProgram

log = logging.getLogger(__name__)

PAUSE_MS = 700
"""A pause this long between two characters ends a clause even without punctuation."""
ALIGNED_AT_ONCE_MS = 60_000
"""The aligner takes 120 seconds, but for that it needs 5 GB of the graphics card, more than the
recogniser. For 60 seconds it is about 3.5 GB. Shorter ones cost time, because it loads its model
again each time it is started."""


class CrispAsr(SpeechProgram):
    """The aligner runs after the recogniser has ended, so a graphics card holds one of them."""

    own_share = 0.6

    def __init__(self, program: Path, model: Path, aligner: Path, *, cpu: bool = False) -> None:
        super().__init__(program, model, aligner, cpu=cpu)

    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        command = ["--backend", "qwen3", "-m", models[0], "-l", "zh", "-oj", *self._device()]
        if terms:
            command += ["--context", ",".join(terms)]
        return command

    def _device(self) -> list[str]:
        return ["--gpu-backend", "cpu"] if self.cpu else []

    def finished(self, line: str) -> bool:
        return line.startswith("crispasr: transcribed")

    def parse(self, output: dict[str, Any]) -> list[Heard]:
        return [
            Heard(item["offsets"]["from"], item["offsets"]["to"], item["text"])
            for item in output["transcription"]
        ]

    def timed(self, desk: Desk, pieces: Sequence[Piece], progress: Progress) -> list[Piece]:
        spoken = [piece for piece in pieces if piece.text.strip()]
        out: list[Piece] = []
        for number, group in enumerate(_groups(spoken)):
            out += self._align(desk, group, desk.work / f"g{number:04d}.wav")
            progress(self.own_share + (1 - self.own_share) * len(out) / len(spoken))
        return out

    def _align(self, desk: Desk, group: Sequence[Piece], wav: Path) -> list[Piece]:
        """Where the aligner fails or disagrees with the text, a piece keeps the times it has."""
        join([piece.wav for piece in group], wav)
        said, answer = wav.with_suffix(".txt"), wav.with_suffix(".json")
        said.write_text("\n".join(" ".join(p.text.split()) for p in group), "utf-8")
        command = ["--align-only", "-am", desk.models[1], *self._device(), "-f", desk.name(wav)]
        command += ["--text-file", desk.name(said), "--align-granularity", "word"]
        command += ["--align-format", "json", "--align-output", desk.name(answer)]
        length_ms = sum(piece.span.end_ms - piece.span.start_ms for piece in group)
        try:
            self.run(desk, command, length_ms, lambda _: None)
            words: list[dict[str, Any]] = json.loads(answer.read_bytes().decode("utf-8", "replace"))
        except (AppError, OSError, ValueError) as exc:
            log.warning("no times for %d pieces: %r", len(group), exc)
            return list(group)
        return _with_times(group, words)


def _groups(pieces: Sequence[Piece]) -> list[list[Piece]]:
    """Neighbours together, as many as the aligner takes."""
    out: list[list[Piece]] = []
    size = 0
    for piece in pieces:
        length = piece.span.end_ms - piece.span.start_ms
        if not out or size + length > ALIGNED_AT_ONCE_MS:
            out.append([])
            size = 0
        out[-1].append(piece)
        size += length
    return out


def _with_times(group: Sequence[Piece], words: Sequence[dict[str, Any]]) -> list[Piece]:
    """The words of the aligner have no spaces, the text does."""
    letters = [
        (letter, round(word["start"] * 1000), round(word["end"] * 1000))
        for word in words
        for letter in word["word"]
        if not letter.isspace()
    ]
    if [c for c, _, _ in letters] != [c for p in group for c in p.text if not c.isspace()]:
        log.warning("the aligner gave other text than it was asked about")
        return list(group)
    out: list[Piece] = []
    at, offset = 0, 0
    for piece in group:
        length = piece.span.end_ms - piece.span.start_ms
        count = sum(not c.isspace() for c in piece.text)
        times = [
            (min(max(start - offset, 0), length), min(max(end - offset, 0), length))
            for _, start, end in letters[at : at + count]
        ]
        out.append(replace(piece, heard=tuple(_clauses(piece.text, times))))
        at, offset = at + count, offset + length
    return out


def _clauses(text: str, times: Sequence[tuple[int, int]]) -> list[Heard]:
    """The text cut into clauses, each timed by its own characters. `times` has one entry for each
    character that is not a space."""
    out: list[Heard] = []
    at = 0
    for clause in clauses.split(text):
        begun = False
        for letter in clause:
            if letter.isspace():
                if begun:
                    out[-1] = Heard(out[-1].start_ms, out[-1].end_ms, out[-1].text + letter)
                continue
            start, end = times[at]
            at += 1
            if begun and start - out[-1].end_ms < PAUSE_MS:
                last = out[-1]
                out[-1] = Heard(last.start_ms, max(last.end_ms, end), last.text + letter)
            else:
                out.append(Heard(start, end, letter))
                begun = True
    return out
