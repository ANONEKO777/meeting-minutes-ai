from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from backend.core import vad
from backend.core.errors import AppError
from backend.core.model import AsrSegment, Span, Step, Track
from backend.core.ports import Cancelled
from backend.core.terms import recited
from backend.engines import paths
from backend.engines.chunks import grouped
from backend.engines.crispasr import CrispAsr
from backend.engines.program import Desk, Heard, SpeechProgram
from backend.engines.settings import CrispAsrFiles, EngineSettings, build_ports
from backend.engines.whispercpp import WhisperCpp
from tests.core.fake_engine import NAMES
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


class FakeCrispAsr(CrispAsr):
    """The real engine, with `fake_engine.py` as the program."""

    def __init__(self, says: str) -> None:
        program = Path(sys.executable)
        super().__init__(program, program, program)
        self.first = [str(Path(__file__).with_name("fake_engine.py")), says]

    def run(
        self, desk: Desk, arguments: Sequence[str], audio_ms: int, on_line: Callable[[str], None]
    ) -> None:
        super().run(desk, [*self.first, *arguments], audio_ms, on_line)


def test_qwen_text_is_cut_into_clauses_with_the_times_of_the_aligner(tmp_path: Path) -> None:
    wav = write_wav(tmp_path / "a.wav", 60_000)
    spans = [Span(1000, 5000), Span(20_000, 24_000)]
    made, seen = run(FakeCrispAsr("clauses"), wav, spans)
    # The fake aligner gives each character 100 ms and stops for a second before the last one.
    assert made == [
        AsrSegment(1000, 2000, "先用 Docker 試，", Track.MIC),
        AsrSegment(2000, 2100, "好", Track.MIC),
        AsrSegment(3100, 3200, "嗎", Track.MIC),
        AsrSegment(20_000, 21_000, "先用 Docker 試，", Track.MIC),
        AsrSegment(21_000, 21_100, "好", Track.MIC),
        AsrSegment(22_100, 22_200, "嗎", Track.MIC),
    ]
    assert seen == sorted(seen)
    assert seen[-1] == 1.0


@pytest.mark.parametrize("says", ["other-words", "no-times"])
def test_qwen_text_without_times_is_kept_whole(tmp_path: Path, says: str) -> None:
    wav = write_wav(tmp_path / "a.wav", 9000)
    made, _ = run(FakeCrispAsr(says), wav, [Span(1000, 5000)])
    assert made == [AsrSegment(1000, 5000, "先用試試", Track.MIC)]


@pytest.mark.parametrize(
    ("says", "expected"), [("loops", ["對"] * 2), ("always-loops", ["對" * 500])]
)
def test_a_piece_in_which_the_model_repeats_itself_is_heard_again_in_halves(
    tmp_path: Path, says: str, expected: list[str]
) -> None:
    wav = write_wav(tmp_path / "a.wav", 30_000)
    made, _ = run(FakeCrispAsr(says), wav, [Span(0, 9000), Span(10_000, 20_000)])
    assert [segment.text for segment in made] == expected
    assert (made[0].start_ms, made[-1].end_ms) == (0, 20_000)


def test_names_read_back_on_a_short_noise_are_still_known_after_it_is_heard_again(
    tmp_path: Path,
) -> None:
    wav = write_wav(tmp_path / "a.wav", 9000)
    made, _ = run(FakeCrispAsr("recites"), wav, [Span(0, 3000)])
    texts = [segment.text for segment in made]
    assert len(texts) == 2
    assert recited(texts, NAMES) == [True, True]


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


def test_a_file_that_is_missing_is_named_before_a_run_starts(tmp_path: Path) -> None:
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
