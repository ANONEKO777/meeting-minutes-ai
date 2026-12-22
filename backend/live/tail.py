from __future__ import annotations

from pathlib import Path

import numpy as np

from backend.live.audio import BYTES_PER_SAMPLE, SAMPLE_RATE, SAMPLES_PER_MS, Samples

_READ_BYTES = 30 * SAMPLE_RATE * BYTES_PER_SAMPLE


class PcmTail:
    """Reads what the recorder has added to one track since the last call."""

    def __init__(self, path: Path, *, newest_ms: int) -> None:
        """Begins at most `newest_ms` before the present end of the file."""
        self._path = path
        size = path.stat().st_size if path.exists() else 0
        skipped = max(0, size // BYTES_PER_SAMPLE // SAMPLES_PER_MS - newest_ms)
        self.start_ms = skipped
        self._at = skipped * SAMPLES_PER_MS * BYTES_PER_SAMPLE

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
