from __future__ import annotations

from pathlib import Path

import numpy as np

from backend.core.echo import EchoRemover
from backend.core.model import Track
from backend.live.audio import BYTES_PER_SAMPLE, SAMPLE_RATE, SAMPLES_PER_MS, Samples

_READ_BYTES = 30 * SAMPLE_RATE * BYTES_PER_SAMPLE


class PcmTail:
    """Reads what the recorder has added to one track since the last call."""

    def __init__(self, path: Path, *, start_ms: int = 0) -> None:
        self._path = path
        self._at = start_ms * SAMPLES_PER_MS * BYTES_PER_SAMPLE

    def read(self) -> Samples:
        """The next samples, at most 30 seconds of them. Empty when there is nothing new, also
        when the recorder has not made the file yet. Half a sample at the end waits for its other
        byte."""
        try:
            with self._path.open("rb") as file:
                file.seek(self._at)
                data = file.read(_READ_BYTES)
        except FileNotFoundError:
            data = b""
        data = data[: len(data) - len(data) % BYTES_PER_SAMPLE]
        self._at += len(data)
        return np.frombuffer(data, dtype="<i2").astype(np.int16)


class TracksTail:
    """Reads what the recorder has added to a meeting, the microphone without what it heard of
    the computer's sound. That comes about 0.4 seconds behind."""

    def __init__(self, folder: Path, *, newest_ms: int) -> None:
        """Begins at most `newest_ms` before the present end, with both tracks at the same time."""
        paths = {track: folder / f"{track}.pcm" for track in (Track.MIC, Track.SYSTEM)}
        size = max(path.stat().st_size if path.exists() else 0 for path in paths.values())
        self.start_ms = max(0, size // BYTES_PER_SAMPLE // SAMPLES_PER_MS - newest_ms)
        self._tails = {t: PcmTail(path, start_ms=self.start_ms) for t, path in paths.items()}
        self._system_file = paths[Track.SYSTEM]
        self._echo = EchoRemover()
        self._mic: Samples = np.zeros(0, dtype=np.int16)
        self._played = self._mic

    def read(self) -> dict[Track, Samples]:
        mic, system = (tail.read() for tail in self._tails.values())
        self._mic = np.concatenate([self._mic, mic])
        self._played = np.concatenate([self._played, system])
        if not self._system_file.exists():
            self._played = np.zeros_like(self._mic)
        # The recorder writes one track after the other, so one may be a step ahead.
        both = min(len(self._mic), len(self._played))
        clean = self._echo.feed(self._mic[:both], self._played[:both])
        self._mic, self._played = self._mic[both:], self._played[both:]
        return {Track.MIC: clean, Track.SYSTEM: system}

    def rest(self) -> Samples:
        """The end of the microphone track, once nothing more is recorded."""
        silence = np.zeros_like(self._mic)
        last = np.concatenate([self._echo.feed(self._mic, silence), self._echo.flush()])
        self._mic = self._played = silence[:0]
        return last
