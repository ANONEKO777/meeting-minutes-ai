"""The speech score, with a network that hears a voice the way silero-vad does: only when it is
loud enough, and wrongly when it clips."""

from __future__ import annotations

import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from numpy.typing import NDArray

from backend.core import vad
from backend.core.model import Span

Sound = NDArray[np.float32]


class Network:
    def run(self, _: None, given: dict[str, Any]) -> tuple[NDArray[np.float32], Any]:
        frames: Sound = given["input"][:, vad.CONTEXT_SAMPLES :]
        level = np.sqrt((frames**2).mean(axis=1))
        clipped = (np.abs(frames) >= 1).mean(axis=1) > 0.1
        return ((level > 0.05) | clipped).astype(np.float32)[:, None], given["state"]


def tone(level_db: float, frames: int) -> Sound:
    at = np.arange(frames * vad.WINDOW_SAMPLES, dtype=np.float32)
    return np.sin(at / 5) * np.float32(np.sqrt(2) * 10 ** (level_db / 20))


def scores(*sounds: Sound, played_db: float = -90) -> list[float]:
    score = vad.speech_score(Network())
    frames = np.concatenate(sounds).reshape(-1, vad.WINDOW_SAMPLES)
    return [score(frame, tone(played_db, 1)) for frame in frames]


@pytest.mark.parametrize("level_db", [-20, -35, -48])
def test_a_voice_counts_however_quiet_it_was_recorded(level_db: float) -> None:
    assert scores(tone(level_db, 5)) == [1.0] * 5


def test_silence_stays_silence() -> None:
    assert scores(tone(-90, 5)) == [0.0] * 5


def test_a_copy_that_would_clip_does_not_count() -> None:
    class HearsOnlyClipping(Network):
        def run(self, _: None, given: dict[str, Any]) -> tuple[NDArray[np.float32], Any]:
            clipped = (np.abs(given["input"]) >= 1).mean(axis=1) > 0.1
            return clipped.astype(np.float32)[:, None], given["state"]

    score = vad.speech_score(HearsOnlyClipping())
    for level_db in range(-60, -5):
        assert score(tone(level_db, 1), tone(-90, 1)) == 0.0


def test_a_quiet_sound_does_not_count_on_the_microphone_while_the_computer_plays() -> None:
    assert scores(tone(-45, 5), played_db=-30) == [0.0] * 5
    assert scores(tone(-20, 5), played_db=-30) == [1.0] * 5


def test_a_slammed_door_deafens_for_one_second_only() -> None:
    second = 1000 // vad.FRAME_MS
    after = scores(tone(-5, 1), tone(-45, 2 * second))[1:]
    assert after[: second - 1] == [0.0] * (second - 1)
    assert after[second:] == [1.0] * second


def test_a_quiet_file_has_the_speech_a_loud_one_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def load(_model: Path) -> Network:
        return Network()

    monkeypatch.setattr(vad, "load", load)

    def spans(level_db: float) -> list[Span]:
        sound = np.concatenate([tone(-90, 30), tone(level_db, 40), tone(-90, 50)])
        with wave.open(str(tmp_path / "a.wav"), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(vad.SAMPLE_RATE)
            writer.writeframes((sound * 32767).astype("<i2").tobytes())
        silero = vad.SileroVad(tmp_path / "vad.onnx")
        return silero.speech(tmp_path / "a.wav", progress=lambda _: None, cancel=threading.Event())

    assert spans(-45) == spans(-20) == [Span(960 - vad.PAD_MS, 2240 + vad.PAD_MS)]
