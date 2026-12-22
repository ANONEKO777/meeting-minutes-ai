"""What the speech programs have in common: a fresh process for each run, given short wav files
and writing one JSON file for each."""

from __future__ import annotations

import json
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from backend.core import processes
from backend.core.errors import AppError
from backend.core.model import AsrSegment, Span, Track
from backend.core.zh_script import traditional
from backend.engines.chunks import cut, grouped
from backend.engines.paths import launch, work_folder

log = logging.getLogger(__name__)

_TIMEOUT_BASE_S = 600.0
_TIMEOUT_PER_AUDIO = 4.0
_MAX_COMMAND_CHARS = 24_000
"""Windows takes 32,767 characters."""
_DLL_NOT_FOUND = 0xC0000135


@dataclass(frozen=True, slots=True)
class Heard:
    """Text with times from the start of the piece it was heard in."""

    start_ms: int
    end_ms: int
    text: str


class SpeechProgram(ABC):
    def __init__(self, program: Path, *models: Path, cpu: bool = False) -> None:
        self.program, self.cpu = program.absolute(), cpu
        self.files = (self.program, *(model.absolute() for model in models))

    @property
    def key(self) -> str:
        """Changes with everything that can change what is recognised."""
        models = "|".join(f"{file.name}:{file.stat().st_size}" for file in self.files[1:])
        return f"{type(self).__name__}|{self.program.stat().st_size}|{models}"

    @abstractmethod
    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        """The arguments before the files."""

    @abstractmethod
    def parse(self, output: dict[str, Any]) -> list[Heard]: ...

    @abstractmethod
    def finished(self, line: str) -> bool:
        """Whether a line of stderr says that one file is done."""

    def transcribe(
        self,
        wav: Path,
        spans: Sequence[Span],
        track: Track,
        *,
        terms: Sequence[str],
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[AsrSegment]:
        pieces = grouped(spans)
        ready = launch(self.files[1:])
        if ready is None:
            raise AppError("model_path", "模型所在的資料夾名稱無法使用，請改放到英文名稱的資料夾。")
        total = sum(piece.end_ms - piece.start_ms for piece in pieces) or 1
        done, ended = 0, 0

        def on_line(line: str) -> None:
            nonlocal done, ended
            if self.finished(line) and ended < len(pieces):
                done += pieces[ended].end_ms - pieces[ended].start_ms
                ended += 1
                progress(done / total)

        segments: list[AsrSegment] = []
        with work_folder() as work:
            folder = ready.folder or work
            fixed = [str(self.program), *self.command(ready.names, terms)]
            wavs = cut(wav, pieces, work, cancel)
            shown = [p.name if folder == work else str(p) for p in wavs]
            for batch in _batches(shown, _MAX_COMMAND_CHARS - sum(len(a) + 3 for a in fixed)):
                command = list(fixed)
                for name in batch:
                    command += ["-of", name.removesuffix(".wav")]
                for name in batch:
                    command += ["-f", name]
                self._run(command, folder, total / 1000, on_line, cancel)
            for piece, file in zip(pieces, wavs, strict=True):
                segments += self._read(file.with_suffix(".json"), piece, track)
        written = traditional([segment.text for segment in segments])
        return [replace(s, text=text) for s, text in zip(segments, written, strict=True)]

    def _run(
        self,
        command: Sequence[str],
        folder: Path,
        audio_s: float,
        on_line: Callable[[str], None],
        cancel: threading.Event,
    ) -> None:
        name = self.program.name
        try:
            ended = processes.run(
                command,
                timeout_s=_TIMEOUT_BASE_S + _TIMEOUT_PER_AUDIO * audio_s,
                cancel=cancel,
                folder=folder,
                on_line=on_line,
            )
        except processes.TimedOut as exc:
            raise AppError("asr_timeout", "語音辨識花費的時間過長，已停止。") from exc
        except OSError as exc:
            log.warning("%s cannot start: %s", name, exc)
            raise AppError(
                "asr_cannot_start", f"無法啟動語音辨識程式「{name}」，請重新下載。"
            ) from exc
        if ended.code & 0xFFFFFFFF == _DLL_NOT_FOUND:
            raise AppError(
                "vc_runtime_missing",
                "缺少 Microsoft Visual C++ 執行階段，請安裝後再試一次："
                "https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist",
            )
        if ended.code != 0:
            log.warning("%s exited with %d: %s", name, ended.code, ended.tail)
            raise AppError("asr_failed", f"語音辨識程式異常結束（代碼 {ended.code}）。")

    def _read(self, output: Path, piece: Span, track: Track) -> list[AsrSegment]:
        """An engine may time text past the end of what it was given, because it pads it."""
        try:
            raw: object = json.loads(output.read_bytes().decode("utf-8", errors="replace"))
            heard = self.parse(cast("dict[str, Any]", raw))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("%s: unreadable result: %r", self.program.name, type(exc))
            raise AppError("asr_output", "語音辨識程式的結果無法讀取。") from exc
        length = piece.end_ms - piece.start_ms
        return [
            AsrSegment(
                piece.start_ms + min(h.start_ms, length),
                piece.start_ms + min(max(h.start_ms, h.end_ms), length),
                text,
                track,
            )
            for h in heard
            if (text := h.text.replace("\ufffd", "").strip())
        ]


def _batches(names: Sequence[str], room: int) -> Iterator[list[str]]:
    """The names that fit on one command line, each written twice."""
    batch: list[str] = []
    size = 0
    for name in names:
        cost = 2 * len(name) + 16
        if batch and size + cost > room:
            yield batch
            batch, size = [], 0
        batch.append(name)
        size += cost
    if batch:
        yield batch
