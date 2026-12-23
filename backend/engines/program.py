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
from backend.engines.chunks import cut, grouped, halved
from backend.engines.paths import launch, work_folder

log = logging.getLogger(__name__)

_TIMEOUT_BASE_S = 600.0
_TIMEOUT_PER_AUDIO = 4.0
_MAX_COMMAND_CHARS = 24_000
"""Windows takes 32,767 characters."""
_DLL_NOT_FOUND = 0xC0000135
_FASTEST = 10
"""Characters a second."""
_FEWEST_TO_LOOP = 40

Progress = Callable[[float], None]


@dataclass(frozen=True, slots=True)
class Heard:
    """Text with times from the start of the piece it was heard in."""

    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class Piece:
    """A stretch of the meeting, the file it was cut to, and what was heard in it."""

    span: Span
    wav: Path
    heard: tuple[Heard, ...]

    @property
    def text(self) -> str:
        return "".join(heard.text for heard in self.heard)

    @property
    def letters(self) -> int:
        return len(self.text)

    @property
    def loops(self) -> bool:
        """Twice as fast as people speak: the model repeats itself (`docs/m0/asr.md`)."""
        length_ms = self.span.end_ms - self.span.start_ms
        return self.letters > _FEWEST_TO_LOOP and self.letters * 1000 > _FASTEST * length_ms


@dataclass(frozen=True, slots=True)
class Desk:
    """Where one run works."""

    wav: Path
    work: Path
    folder: Path
    """The working folder of the program."""
    models: tuple[str, ...]
    """How the models are named there."""
    cancel: threading.Event

    def name(self, file: Path) -> str:
        """How a file of `work` is named to the program."""
        return file.name if self.folder == self.work else str(file)


class SpeechProgram(ABC):
    own_share = 1.0
    """How much of the time the recogniser itself takes."""

    def __init__(self, program: Path, *models: Path, cpu: bool = False) -> None:
        self.program, self.cpu = program.absolute(), cpu
        self.files = (self.program, *(model.absolute() for model in models))

    @property
    def key(self) -> str:
        """Changes with everything that can change what is recognised."""
        models = "|".join(f"{file.name}:{file.stat().st_size}" for file in self.files[1:])
        return f"{type(self).__name__}|2|{self.program.stat().st_size}|{models}"

    @abstractmethod
    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        """The arguments before the files."""

    @abstractmethod
    def parse(self, output: dict[str, Any]) -> list[Heard]: ...

    @abstractmethod
    def finished(self, line: str) -> bool:
        """Whether a line of stderr says that one file is done."""

    def timed(self, desk: Desk, pieces: Sequence[Piece], progress: Progress) -> list[Piece]:
        """For an engine whose times are found by another model, after its own is gone."""
        return list(pieces)

    def transcribe(
        self,
        wav: Path,
        spans: Sequence[Span],
        track: Track,
        *,
        terms: Sequence[str],
        progress: Progress,
        cancel: threading.Event,
    ) -> list[AsrSegment]:
        ready = launch(self.files[1:])
        if ready is None:
            raise AppError("model_path", "模型所在的資料夾名稱無法使用，請改放到英文名稱的資料夾。")
        with work_folder() as work:
            desk = Desk(wav, work, ready.folder or work, ready.names, cancel)
            pieces = self._hear(desk, grouped(spans), terms, progress)
            pieces = self._again(desk, pieces, spans, terms)
            pieces = self.timed(desk, pieces, progress)
        segments = [segment for piece in pieces for segment in _segments(piece, track)]
        written = traditional([segment.text for segment in segments])
        return [replace(s, text=text) for s, text in zip(segments, written, strict=True)]

    def _hear(
        self, desk: Desk, spans: Sequence[Span], terms: Sequence[str], progress: Progress
    ) -> list[Piece]:
        total = sum(span.end_ms - span.start_ms for span in spans) or 1
        done, ended = 0, 0

        def on_line(line: str) -> None:
            nonlocal done, ended
            if self.finished(line) and ended < len(spans):
                done += spans[ended].end_ms - spans[ended].start_ms
                ended += 1
                progress(done / total * self.own_share)

        fixed = self.command(desk.models, terms)
        room = _MAX_COMMAND_CHARS - len(str(self.program)) - sum(len(a) + 3 for a in fixed)
        wavs = cut(desk.wav, spans, desk.work, desk.cancel)
        for batch in _batches([desk.name(wav) for wav in wavs], room):
            command = list(fixed)
            for name in batch:
                command += ["-of", name.removesuffix(".wav")]
            for name in batch:
                command += ["-f", name]
            self.run(desk, command, total, on_line)
        return [
            Piece(span, wav, self._read(wav.with_suffix(".json")))
            for span, wav in zip(spans, wavs, strict=True)
        ]

    def _again(
        self, desk: Desk, pieces: Sequence[Piece], spans: Sequence[Span], terms: Sequence[str]
    ) -> list[Piece]:
        """A piece in which the model repeats itself is heard once more in two halves, which gives
        it another start. Of the two results the one with less text counts."""
        halves = {piece.span: halved(piece.span, spans) for piece in pieces if piece.loops}
        if not halves:
            return list(pieces)
        log.warning("%d pieces are heard again, because the text repeats itself", len(halves))
        fresh = self._hear(desk, [h for two in halves.values() for h in two], terms, _no_progress)
        heard = {piece.span: piece for piece in fresh}
        out: list[Piece] = []
        for piece in pieces:
            two = [heard[half] for half in halves.get(piece.span, ())]
            better = two and sum(half.letters for half in two) < piece.letters
            out += two if better else [piece]
        return out

    def run(
        self, desk: Desk, arguments: Sequence[str], audio_ms: int, on_line: Callable[[str], None]
    ) -> None:
        name = self.program.name
        try:
            ended = processes.run(
                [str(self.program), *arguments],
                timeout_s=_TIMEOUT_BASE_S + _TIMEOUT_PER_AUDIO * audio_ms / 1000,
                cancel=desk.cancel,
                folder=desk.folder,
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

    def _read(self, output: Path) -> tuple[Heard, ...]:
        try:
            raw: object = json.loads(output.read_bytes().decode("utf-8", errors="replace"))
            return tuple(self.parse(cast("dict[str, Any]", raw)))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("%s: unreadable result: %r", self.program.name, type(exc))
            raise AppError("asr_output", "語音辨識程式的結果無法讀取。") from exc


def _no_progress(_: float) -> None:
    pass


def _segments(piece: Piece, track: Track) -> list[AsrSegment]:
    """An engine may time text past the end of what it was given, because it pads it."""
    begin, length = piece.span.start_ms, piece.span.end_ms - piece.span.start_ms
    return [
        AsrSegment(
            begin + min(h.start_ms, length),
            begin + min(max(h.start_ms, h.end_ms), length),
            text,
            track,
        )
        for h in piece.heard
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
