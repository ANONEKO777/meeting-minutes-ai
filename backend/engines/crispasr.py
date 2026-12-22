"""Qwen3-ASR through CrispASR, with the forced aligner that gives each character its time."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from backend.core import clauses
from backend.engines.program import Heard, SpeechProgram

PAUSE_MS = 700
"""A pause this long between two characters ends a clause even without punctuation."""


class CrispAsr(SpeechProgram):
    def __init__(self, program: Path, model: Path, aligner: Path, *, cpu: bool = False) -> None:
        super().__init__(program, model, aligner, cpu=cpu)

    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        model, aligner = models
        command = ["--backend", "qwen3", "-m", model, "-l", "zh", "-am", aligner, "-ojf"]
        if self.cpu:
            command += ["--gpu-backend", "cpu"]
        if terms:
            command += ["--context", ",".join(terms)]
        return command

    def finished(self, line: str) -> bool:
        return line.startswith("crispasr: transcribed")

    def parse(self, output: dict[str, Any]) -> list[Heard]:
        return [heard for item in output["transcription"] for heard in _clauses(item)]


def _clauses(item: dict[str, Any]) -> list[Heard]:
    """The text cut into clauses, each timed by its own characters. The words of the aligner have
    no spaces, the text does. Where the two do not agree the text is kept whole."""
    text: str = item["text"]
    whole = Heard(item["offsets"]["from"], item["offsets"]["to"], text)
    times = [
        (letter, word["offsets"]["from"], word["offsets"]["to"])
        for word in item.get("words", ())
        for letter in word["text"]
        if not letter.isspace()
    ]
    if [letter for letter, _, _ in times] != [c for c in text if not c.isspace()]:
        return [whole]
    out: list[Heard] = []
    at = 0
    for clause in clauses.split(text):
        begun = False
        for letter in clause:
            if letter.isspace():
                if begun:
                    out[-1] = Heard(out[-1].start_ms, out[-1].end_ms, out[-1].text + letter)
                continue
            _, start, end = times[at]
            at += 1
            if begun and start - out[-1].end_ms < PAUSE_MS:
                last = out[-1]
                out[-1] = Heard(last.start_ms, max(last.end_ms, end), last.text + letter)
            else:
                out.append(Heard(start, end, letter))
                begun = True
    return out
