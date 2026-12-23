"""The real HTTP app with fake engines behind it."""

from __future__ import annotations

import json
import threading
import time
import wave
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from numpy.typing import NDArray

from backend.api.auth import GuardConfig
from backend.core.model import (
    AsrSegment,
    ItemId,
    Minutes,
    Note,
    Origin,
    Span,
    SpeakerId,
    SpeakerTurn,
    Step,
    Track,
    Transcript,
)
from backend.core.pipeline import Ports
from backend.core.ports import Cancelled
from backend.core.terms import for_recogniser
from backend.main import create_app, make_services

TOKEN = "test-token"
RATE = 16_000


def tone(ms: int, level: int = 8000) -> bytes:
    at = np.arange(RATE * ms // 1000)
    return (level * np.sin(at * 2 * np.pi * 220 / RATE)).astype("<i2").tobytes()


def write_wav(path: Path, ms: int) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(tone(ms))
    return path


def samples(wav: Path) -> NDArray[np.int16]:
    with wave.open(str(wav), "rb") as reader:
        return np.frombuffer(reader.readframes(reader.getnframes()), dtype=np.int16)


@dataclass
class FakeEngines:
    """`said` and `voices` are what is in the recording. `ran` lists the calls."""

    spans: list[Span] = field(default_factory=lambda: [Span(0, 4000)])
    said: dict[Track, list[tuple[int, int, str]]] = field(
        default_factory=lambda: {Track.MIX: [(0, 2000, "先補文件。"), (2000, 4000, "好，我來寫。")]}
    )
    voices: list[tuple[int, int, str]] = field(
        default_factory=lambda: [(0, 2000, "A"), (2000, 4000, "B")]
    )
    minutes: bool = True
    names: tuple[str, ...] = ()
    told: Sequence[str] = ()
    """What the recognizer was told to listen for."""
    keys: dict[Step, str] = field(
        default_factory=lambda: {
            step: "1" for step in (Step.VAD, Step.ASR, Step.DIARIZE, Step.MINUTES)
        }
    )
    ran: list[str] = field(default_factory=list[str])
    played: list[str | None] = field(default_factory=list[str | None])
    """For each track, the one the voice detector was told the computer played meanwhile."""
    heard: dict[Track, NDArray[np.int16]] = field(default_factory=dict[Track, NDArray[np.int16]])
    """What the recognizer was given of each track."""
    asked_people: list[int | None] = field(default_factory=list[int | None])
    fail: dict[str, Exception] = field(default_factory=dict[str, Exception])
    block: str | None = None
    blocked: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def ports(self) -> Ports:
        writer = self if self.minutes else None
        terms = for_recogniser(self.names)
        return Ports(self, self, self, writer, dict(self.keys), terms, self.names)

    def _enter(self, name: str, cancel: threading.Event) -> None:
        self.ran.append(name)
        if name in self.fail:
            raise self.fail[name]
        if self.block == name:
            self.blocked.set()
            while not self.release.wait(0.01):
                if cancel.is_set():
                    raise Cancelled

    def speech(
        self,
        wav: Path,
        *,
        played: Path | None = None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[Span]:
        self._enter("vad", cancel)
        self.played.append(played.stem if played else None)
        progress(0.5)
        return self.spans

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
        self._enter(f"asr {track}", cancel)
        self.heard[track] = samples(wav)
        self.told = terms
        progress(1.0)
        return [AsrSegment(start, end, text, track) for start, end, text in self.said[track]]

    def diarize(
        self,
        wav: Path,
        spans: Sequence[Span],
        *,
        speaker_count: int | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[SpeakerTurn]:
        self._enter("diarize", cancel)
        self.asked_people.append(speaker_count)
        return [SpeakerTurn(start, end, SpeakerId(who)) for start, end, who in self.voices]

    def write(
        self,
        transcript: Transcript,
        *,
        keep: Minutes | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> Minutes:
        self._enter("minutes", cancel)
        first = transcript.utterances[0].id
        kept = [n for n in keep.decisions if n.origin is Origin.USER] if keep else []
        notes = (
            Note(ItemId("d1"), "先補文件", (first,), Origin.MODEL),
            Note(ItemId("d2"), "沒人說過的事", (), Origin.MODEL),
        )
        return Minutes("摘要", Origin.MODEL, (), (*notes, *kept), (), (), ())


class Api:
    def __init__(self, client: TestClient, root: Path) -> None:
        # Its types come from a package that is not installed.
        self.http: Any = client
        self.root = root

    def call(self, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        answer = self.http.request(method, f"/api{path}", json=body)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def error(self, method: str, path: str, body: Any = None) -> tuple[int, str]:
        answer = self.http.request(method, f"/api{path}", json=body)
        error = answer.json()["error"]
        assert error["message"]
        return answer.status_code, error["code"]

    def events(self, job_id: str) -> list[tuple[str, dict[str, Any]]]:
        """Every event of the job, once it has ended."""
        text = self.http.get(f"/api/jobs/{job_id}/events").text
        found: list[tuple[str, dict[str, Any]]] = []
        for frame in text.strip().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in frame.splitlines())
            found.append((fields["event"], json.loads(fields["data"])))
        return found

    def process(self, meeting: str, **body: Any) -> tuple[str, dict[str, Any]]:
        """Run to the end and give the last event."""
        job = self.call("POST", f"/meetings/{meeting}/process", body)["job_id"]
        return self.events(job)[-1]

    def imported(self, tmp: Path, ms: int = 4000, **body: Any) -> str:
        file = write_wav(tmp / "週會 錄音.wav", ms)
        return self.call("POST", "/meetings/import", {"path": str(file), **body})["id"]

    def recorded(self, mic: bytes | None, system: bytes | None) -> str:
        made = self.call("POST", "/meetings/record", {})
        for name, data in (("mic.pcm", mic), ("system.pcm", system)):
            if data is not None:
                (Path(made["folder"]) / name).write_bytes(data)
        self.call("POST", f"/meetings/{made['meeting']['id']}/recorded")
        return made["meeting"]["id"]

    def detail(self, meeting: str) -> dict[str, Any]:
        return self.call("GET", f"/meetings/{meeting}")

    def lines(self, meeting: str) -> list[tuple[str | None, str]]:
        """Each utterance as the name shown and the text."""
        transcript = self.detail(meeting)["transcript"]
        names = {s["id"]: s["name"] or s["label"] for s in transcript["speakers"]}
        return [(names.get(u["speaker_id"]), u["text"]) for u in transcript["utterances"]]


@contextmanager
def running(root: Path, engines: FakeEngines) -> Generator[Api]:
    services = make_services(root, ports=engines.ports)
    app = create_app(services, GuardConfig(TOKEN, frozenset({"127.0.0.1"})))
    headers = {"authorization": f"Bearer {TOKEN}"}
    with TestClient(app, base_url="http://127.0.0.1", headers=headers) as client:
        yield Api(client, root)


def wait_for(ready: Callable[[], bool], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
