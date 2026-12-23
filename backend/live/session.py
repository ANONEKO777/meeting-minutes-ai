"""Captions of one meeting while it is being recorded.

One thread does everything in turn: read what the recorder added, cut it, recognise one stretch.
The recording on disk is the queue, so nothing is lost while the speech program loads or
restarts."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from backend.core.errors import AppError
from backend.core.model import LiveCaption, MeetingId, Track
from backend.core.terms import recited
from backend.core.vad import SpeechScore
from backend.core.zh_script import as_written, traditional
from backend.live.audio import Samples
from backend.live.segmenter import Segmenter, Stretch
from backend.live.server import EngineLost
from backend.live.tail import TracksTail

POLL_S = 0.05
ATTEMPTS = 3
CATCH_UP_MS = 30_000
"""How much of what was recorded before the start is still captioned."""
DRAIN_LIMIT_S = 60.0

log = logging.getLogger(__name__)


class SpeechEngine(Protocol):
    """A speech program that stays loaded."""

    def start(self) -> None: ...

    def alive(self) -> bool: ...

    def recognize(self, samples: Samples) -> str: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Ears:
    """What one session listens with."""

    engine: SpeechEngine
    new_score: Callable[[], SpeechScore]
    """Makes the speech score of one track, which has a memory of its own."""
    names: tuple[str, ...] = ()
    """Names to spell the way they are written here."""
    terms: tuple[str, ...] = ()
    """What the program was told to listen for."""


class _Waiting:
    """Stretches nobody has recognised yet. Every final is kept, in order. Of the partials only
    the newest of each track is, and it is served when no final waits, so a slow computer shows
    fewer partials instead of falling behind."""

    def __init__(self) -> None:
        self._finals: deque[tuple[Track, Stretch]] = deque()
        self._partials: dict[Track, Stretch] = {}

    def __len__(self) -> int:
        return len(self._finals)

    def add(self, track: Track, stretch: Stretch) -> None:
        self._partials.pop(track, None)
        if stretch.final:
            self._finals.append((track, stretch))
        else:
            self._partials[track] = stretch

    def take(self) -> tuple[Track, Stretch] | None:
        if self._finals:
            return self._finals.popleft()
        if self._partials:
            track = next(iter(self._partials))
            return track, self._partials.pop(track)
        return None


class LiveSession:
    def __init__(
        self,
        meeting_id: MeetingId,
        folder: Path,
        ears: Ears,
        on_end: Callable[[], None] = lambda: None,
    ) -> None:
        """`on_end` is called once, when the speech program of a session that began is gone."""
        self._on_end = on_end
        self.meeting_id = meeting_id
        self.key = secrets.token_hex(4)
        self.error: AppError | None = None
        self._engine = ears.engine
        self._names = ears.names
        self._terms = ears.terms
        self._recorded = TracksTail(folder, newest_ms=CATCH_UP_MS)
        self._cutters = {
            track: Segmenter(ears.new_score(), start_ms=self._recorded.start_ms)
            for track in (Track.MIC, Track.SYSTEM)
        }
        self._waiting = _Waiting()
        self._sent: list[LiveCaption] = []
        self._newest: dict[str, int] = {}
        self._loaded = threading.Event()
        self._stop = threading.Event()
        self._drain_s = DRAIN_LIMIT_S
        self._thread = threading.Thread(target=self._run, name="live-captions", daemon=True)

    @property
    def ended(self) -> bool:
        return self._thread.ident is not None and not self._thread.is_alive()

    def begin(self) -> None:
        self._thread.start()

    def wait_until_loaded(self) -> None:
        while not self._loaded.wait(POLL_S):
            if self.ended:
                break
        if self.error is not None:
            raise self.error

    def stop(self, drain_s: float = DRAIN_LIMIT_S) -> None:
        """Captions what is left, for at most `drain_s`, then ends the speech program. Returns
        when it is gone."""
        self._drain_s = drain_s
        self._stop.set()
        if not self._loaded.is_set():
            self._engine.close()
        self._thread.join()

    def after(self, count: int) -> list[tuple[int, LiveCaption]]:
        """What a reader who has seen the first `count` messages still needs: each caption as it
        is now, without the versions that were replaced. The number counts that message too."""
        return [
            (number, caption)
            for number, caption in enumerate(self._sent[count:], count + 1)
            if self._newest[caption.id] == number
        ]

    def _run(self) -> None:
        try:
            self._engine.start()
            traditional([""])
            self._loaded.set()
            self._listen()
        except AppError as error:
            self.error = error
        except EngineLost:
            if not self._stop.is_set():
                log.exception("the speech program was lost for good")
                self.error = _lost()
        except Exception:
            log.exception("live captions ended")
            self.error = _lost()
        finally:
            self._engine.close()
            self._on_end()

    def _listen(self) -> None:
        give_up_at: float | None = None
        while True:
            stopping = self._stop.is_set()
            if stopping and give_up_at is None:
                give_up_at = time.monotonic() + self._drain_s
            more = self._read(stopping)
            taken = self._waiting.take()
            if taken is not None and (taken[1].final or not stopping):
                self._caption(*taken)
            elif stopping and not more:
                return
            elif not self._engine.alive():
                self._engine.start()
            elif not more:
                self._stop.wait(POLL_S)
            if give_up_at is not None and time.monotonic() >= give_up_at:
                log.warning("stopped with %d stretches not captioned", len(self._waiting))
                return

    def _read(self, stopping: bool) -> bool:
        added = self._recorded.read()
        more = any(len(samples) for samples, _ in added.values())
        for track, cutter in self._cutters.items():
            samples, played = added[track]
            if len(samples):
                stretches = cutter.feed(samples, played)
            else:
                stretches = cutter.flush() if stopping and not more else []
            for stretch in stretches:
                self._waiting.add(track, stretch)
        return more

    def _caption(self, track: Track, stretch: Stretch) -> None:
        heard = traditional([self._recognize(stretch.samples)])
        text = "" if recited(heard, self._terms)[0] else as_written(heard, self._names)[0]
        name = f"{track}-{stretch.start_ms}"
        # An empty final takes back a partial that turned out to be nothing.
        if text or (stretch.final and name in self._newest):
            self._newest[name] = len(self._sent) + 1
            self._sent.append(
                LiveCaption(name, track, stretch.start_ms, stretch.end_ms, text, stretch.final)
            )

    def _recognize(self, samples: Samples) -> str:
        for left in reversed(range(ATTEMPTS)):
            try:
                return self._engine.recognize(samples)
            except EngineLost as lost:
                log.warning("the speech program was lost, %d attempts left: %s", left, lost)
                if not left:
                    raise
                self._engine.start()
        raise AssertionError("unreachable")


def _lost() -> AppError:
    return AppError(
        "live_engine_lost",
        "即時字幕中斷了，請重新開始字幕。錄音不受影響，結束後仍可產生逐字稿。",
        status=500,
    )
