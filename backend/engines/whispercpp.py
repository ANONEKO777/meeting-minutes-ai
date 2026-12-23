from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from backend.engines.program import Heard, SpeechProgram


class WhisperCpp(SpeechProgram):
    """It is not told the terms. On Windows it reads `--prompt` in the system code page, so a
    Chinese list arrives garbled. A list that did arrive made the rest of a meeting worse
    (`docs/m0/asr.md`, section 7)."""

    def __init__(self, program: Path, model: Path, *, cpu: bool = False) -> None:
        super().__init__(program, model, cpu=cpu)

    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        command = ["-m", *models, "-l", "zh", "-pp", "-oj"]
        if self.cpu:
            command.append("-ng")
        return command

    def finished(self, line: str) -> bool:
        return line.startswith("whisper_print_progress_callback") and "100%" in line

    def parse(self, output: dict[str, Any]) -> list[Heard]:
        return [
            Heard(item["offsets"]["from"], item["offsets"]["to"], item["text"])
            for item in output["transcription"]
        ]
