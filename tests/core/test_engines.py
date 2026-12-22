from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from backend.core import vad
from backend.core.errors import AppError
from backend.core.model import AsrSegment, Span, Step, Track
from backend.core.ports import Cancelled
from backend.engines import paths
from backend.engines.chunks import grouped
from backend.engines.crispasr import CrispAsr
from backend.engines.program import Heard, SpeechProgram
from backend.engines.settings import CrispAsrFiles, EngineSettings, build_ports
from backend.engines.whispercpp import WhisperCpp
from tests.core.support import wait_for, write_wav


class FakeProgram(SpeechProgram):
    """The real way of running a program, with `fake_engine.py` as the program."""

    def __init__(self, *first: str) -> None:
        super().__init__(Path(sys.executable))
        self.first = [str(Path(__file__).with_name("fake_engine.py")), *first]

    def command(self, models: Sequence[str], terms: Sequence[str]) -> list[str]:
        return self.first

    def finished(self, line: str) -> bool:
        return line == "file done"

    def parse(self, output: dict[str, Any]) -> list[Heard]:
        return WhisperCpp(self.program, self.program).parse(output)


def run(
    engine: SpeechProgram, wav: Path, spans: list[Span], cancel: threading.Event | None = None
) -> tuple[list[AsrSegment], list[float]]:
    seen: list[float] = []
    stop = cancel or threading.Event()
    made = engine.transcribe(wav, spans, Track.MIC, terms=(), progress=seen.append, cancel=stop)
    return made, seen


def test_text_comes_back_in_traditional_with_times_of_the_meeting(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "會議.wav", 20_000)
    made, seen = run(FakeProgram("ok"), wav, [Span(1000, 4000), Span(12_000, 14_000)])
    assert made == [
        AsrSegment(1000, 4000, "軟件項目。", Track.MIC),
        AsrSegment(12_000, 14_000, "軟件項目。", Track.MIC),
    ]
    assert seen == [0.6, 1.0]


def test_a_long_meeting_does_not_fit_one_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("backend.engines.program._MAX_COMMAND_CHARS", 400)
    wav = write_wav(tmp_path / "a.wav", 60_000)
    spans = [Span(at, at + 500) for at in range(0, 60_000, 4000)]
    made, _ = run(FakeProgram("ok"), wav, spans)
    assert [s.start_ms for s in made] == [span.start_ms for span in spans]


def test_a_program_that_fails_is_an_error_a_person_can_read(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "a.wav", 2000)
    with pytest.raises(AppError) as failed:
        run(FakeProgram("crash"), wav, [Span(0, 1000)])
    assert failed.value.code == "asr_failed"


def test_cancel_ends_the_program_and_removes_the_pieces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(paths, "work_base", lambda: work)
    wav, started, cancel = write_wav(tmp_path / "a.wav", 2000), tmp_path / "on", threading.Event()

    def stop() -> None:
        wait_for(started.exists)
        cancel.set()

    threading.Thread(target=stop).start()
    with pytest.raises(Cancelled):
        run(FakeProgram("hang", str(started)), wav, [Span(0, 1000)], cancel)
    assert list(work.iterdir()) == []


def word(text: str, start: int, end: int) -> dict[str, Any]:
    return {"text": text, "offsets": {"from": start, "to": end}}


def crisp(text: str, words: list[dict[str, Any]]) -> list[Heard]:
    item = {"text": text, "offsets": {"from": 0, "to": 9000}, "words": words}
    nowhere = Path("none")
    return CrispAsr(nowhere, nowhere, nowhere).parse({"transcription": [item]})


def test_qwen_text_is_cut_into_clauses_with_the_times_of_the_aligner() -> None:
    words = [word("先", 100, 200), word("用", 200, 400), word("Docker", 400, 900)]
    words += [word("試，", 900, 1200), word("好", 1300, 1500), word("嗎", 3000, 3200)]
    assert crisp("先用 Docker 試，好嗎", words) == [
        Heard(100, 1200, "先用 Docker 試，"),
        Heard(1300, 1500, "好"),
        Heard(3000, 3200, "嗎"),
    ]


def test_qwen_text_the_aligner_disagrees_with_is_kept_whole() -> None:
    assert crisp("先用試試", [word("別的", 0, 100)]) == [Heard(0, 9000, "先用試試")]
    assert crisp("先用試試", []) == [Heard(0, 9000, "先用試試")]


def test_nearby_speech_is_heard_together_and_long_pauses_are_left_out() -> None:
    spans = [Span(0, 5000), Span(5500, 9000), Span(15_000, 30_000), Span(30_400, 44_000)]
    assert grouped(spans) == [Span(0, 9000), Span(15_000, 30_000), Span(30_400, 44_000)]


def test_speech_spans() -> None:
    def frames(*parts: tuple[float, int]) -> vad.Probs:
        levels = [np.full(ms // vad.FRAME_MS, p, dtype=np.float32) for p, ms in parts]
        return np.concatenate(levels)

    short_pause = frames((0.0, 1024), (0.9, 1024), (0.0, 128), (0.9, 1024), (0.0, 2048))
    assert vad.speech_spans(short_pause, 5248) == [Span(1024 - 150, 3200 + 150)]
    cough = frames((0.0, 1024), (0.9, 128), (0.0, 1024))
    assert vad.speech_spans(cough, 2176) == []
    to_the_end = frames((0.9, 3200))
    assert vad.speech_spans(to_the_end, 3200) == [Span(0, 3200)]
    long = frames((0.9, 19_200), (0.6, 64), (0.9, 32_000))
    spans = vad.speech_spans(long, 51_264)
    assert [s.end_ms for s in spans[:-1]] == [s.start_ms for s in spans[1:]]
    assert spans[0].end_ms in range(19_200, 19_265)
    assert max(s.end_ms - s.start_ms for s in spans) <= vad.LONGEST_MS


def test_what_is_missing_is_named_before_a_run_starts(tmp_path: Path) -> None:
    with pytest.raises(AppError) as nothing:
        build_ports(None)
    assert nothing.value.code == "asr_missing"
    files = [tmp_path / name for name in ("vad.onnx", "crispasr", "model.gguf", "aligner.gguf")]
    for file in files[:3]:
        file.write_bytes(b"x")
    settings = EngineSettings(files[0], CrispAsrFiles(*files[1:]))
    with pytest.raises(AppError) as partly:
        build_ports(settings)
    assert (partly.value.code, "aligner.gguf" in partly.value.message) == ("model_missing", True)
    files[3].write_bytes(b"x")
    before = build_ports(settings).keys[Step.ASR]
    files[2].write_bytes(b"another model")
    assert build_ports(settings).keys[Step.ASR] != before
