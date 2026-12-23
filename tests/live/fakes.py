from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from backend.core.errors import AppError
from backend.core.terms import for_recogniser
from backend.live.audio import Samples
from backend.live.server import EngineLost
from backend.live.session import Ears
from tests.live.sounds import loudness

WORDS = {
    4000: "一",
    6000: "说话",
    8000: "会议",
    10000: "软件",
    14000: "请林升说明",
    18000: "云杉,林升,研华。",
}


class FakeEngine:
    """Answers with the word that the loudness of a piece stands for."""

    def __init__(self) -> None:
        self.starts = 0
        self.closed = threading.Event()
        self.heard: list[Samples] = []
        self.asked = threading.Event()
        self.gate = threading.Event()
        self.gate.set()
        """Cleared, it holds every answer back, like a computer that is too slow."""
        self.failures = 0
        """How many of the next answers are a crash."""
        self.load: Callable[[], None] = lambda: None
        self._alive = False

    def start(self) -> None:
        self.load()
        if self.closed.is_set():
            raise EngineLost("closed")
        self.starts += 1
        self._alive = True

    def alive(self) -> bool:
        return self._alive

    def crash(self) -> None:
        self._alive = False

    def recognize(self, samples: Samples) -> str:
        self.asked.set()
        self.gate.wait(10)
        if self.failures or not self._alive:
            self.failures = max(0, self.failures - 1)
            self._alive = False
            raise EngineLost("crashed")
        self.heard.append(samples)
        level = int(np.median(np.abs(samples)))
        return next((word for known, word in WORDS.items() if abs(known - level) < 500), "")

    def close(self) -> None:
        self.closed.set()
        self._alive = False


def broken_load() -> None:
    raise AppError("live_engine_failed", "壞了")


def ears(engine: FakeEngine, names: tuple[str, ...] = ()) -> Ears:
    return Ears(engine, lambda: loudness, names, for_recogniser(names))


def append(path: Path, samples: Samples) -> None:
    with path.open("ab") as file:
        file.write(samples.tobytes())


def wait_for(condition: Callable[[], bool], timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.01)
