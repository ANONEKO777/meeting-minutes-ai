from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.api.live import router
from backend.core.errors import AppError
from backend.live.service import LiveCaptions
from tests.live.fakes import FakeEngine, append, broken_load, ears, wait_for
from tests.live.sounds import silence, speech


class App:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.engines: list[FakeEngine] = []
        self.next_engine = FakeEngine()
        self.gate = threading.Lock()
        self.live = LiveCaptions(lambda meeting: folder / meeting, self._ears, self.gate)
        app = FastAPI()
        app.include_router(router(self.live))
        app.add_exception_handler(AppError, _answer)
        self.http: Any = TestClient(app)
        for name in ("m1", "m2"):
            (folder / name).mkdir()

    def _ears(self) -> Any:
        engine, self.next_engine = self.next_engine, FakeEngine()
        self.engines.append(engine)
        return ears(engine)

    def say(self, meeting: str, level: int = 8000) -> None:
        append(self.folder / meeting / "mic.pcm", speech(900, level))
        append(self.folder / meeting / "mic.pcm", silence(1000))

    def events(self, meeting: str, seen: str | None = None) -> list[dict[str, Any]]:
        """Every event until the server ends the stream."""
        headers = {"Last-Event-ID": seen} if seen else {}
        body = self.http.get(f"/api/live/{meeting}/events", headers=headers).text
        events: list[dict[str, Any]] = []
        for block in filter(None, body.split("\n\n")):
            fields = dict(line.split(": ", 1) for line in block.splitlines())
            events.append({**fields, "data": json.loads(fields["data"])})
        return events


async def _answer(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, AppError)
    return JSONResponse({"error": {"code": error.code}}, status_code=error.status)


@pytest.fixture
def app(tmp_path: Path) -> App:
    return App(tmp_path)


def test_a_session_from_start_to_stop(app: App) -> None:
    assert app.http.post("/api/live/m1/start").status_code == 200
    assert app.gate.locked()
    app.say("m1")
    append(app.folder / "m1" / "mic.pcm", speech(900, 6000))
    assert app.http.post("/api/live/m1/stop").status_code == 200
    assert not app.gate.locked()
    assert app.engines[0].closed.is_set()
    *captions, done = app.events("m1")
    assert [(c["event"], c["data"]["text"], c["data"]["final"]) for c in captions] == [
        ("caption", "會議", True),
        ("caption", "說話", True),
    ]
    assert set(captions[0]["data"]) == {"id", "track", "start_ms", "end_ms", "text", "final"}
    assert done["event"] == "done"


def test_a_new_subscriber_gets_the_captions_so_far_and_then_the_new_ones(app: App) -> None:
    app.http.post("/api/live/m1/start")
    app.say("m1", 6000)
    session = app.live.session(_id("m1"))
    wait_for(lambda: len(session.after(0)) == 1)
    got: list[dict[str, Any]] = []
    reader = threading.Thread(target=lambda: got.extend(app.events("m1")))
    reader.start()
    app.say("m1", 8000)
    wait_for(lambda: len(session.after(0)) == 2)
    app.http.post("/api/live/m1/stop")
    reader.join(5)
    assert [event["data"].get("text") for event in got] == ["說話", "會議", None]


def test_a_reader_that_connects_again_gets_only_what_it_missed(app: App) -> None:
    app.http.post("/api/live/m1/start")
    app.say("m1", 6000)
    app.say("m1", 8000)
    app.http.post("/api/live/m1/stop")
    first, *rest = app.events("m1")
    assert app.events("m1", seen=first["id"]) == rest
    again = app.http.get("/api/live/m1/events", headers={"Last-Event-ID": rest[-1]["id"]})
    assert again.status_code == 204


def test_only_one_session_at_a_time(app: App) -> None:
    app.http.post("/api/live/m1/start")
    refused = app.http.post("/api/live/m2/start")
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "live_busy")
    app.http.post("/api/live/m2/stop")
    assert app.gate.locked()
    app.http.post("/api/live/m1/stop")
    assert app.http.post("/api/live/m2/start").status_code == 200
    app.http.post("/api/live/m2/stop")


def test_a_window_that_reloads_starts_again_and_keeps_the_session(app: App) -> None:
    app.http.post("/api/live/m1/start")
    app.say("m1", 6000)
    session = app.live.session(_id("m1"))
    wait_for(lambda: len(session.after(0)) == 1)
    assert app.http.post("/api/live/m1/start").status_code == 200
    app.say("m1", 8000)
    app.http.post("/api/live/m1/stop")
    assert [event["data"].get("text") for event in app.events("m1")] == ["說話", "會議", None]
    assert len(app.engines) == 1


def test_two_starts_of_one_meeting_at_once_both_wait_for_the_same_session(app: App) -> None:
    loading, loaded = threading.Event(), threading.Event()
    app.next_engine.load = lambda: (loading.set(), loaded.wait(5)) and None
    codes: list[int] = []
    starts = [
        threading.Thread(
            target=lambda: codes.append(app.http.post("/api/live/m1/start").status_code)
        )
        for _ in range(2)
    ]
    for start in starts:
        start.start()
    assert loading.wait(5)
    starts[0].join(0.3)
    assert codes == []
    loaded.set()
    for start in starts:
        start.join(5)
    assert codes == [200, 200] and len(app.engines) == 1
    app.http.post("/api/live/m1/stop")


def test_no_session_while_another_part_has_a_model_loaded(app: App) -> None:
    with app.gate:
        refused = app.http.post("/api/live/m1/start")
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "model_busy")
    assert app.http.post("/api/live/m1/start").status_code == 200
    app.http.post("/api/live/m1/stop")


def test_a_backend_that_ends_does_not_wait_for_the_captions_that_are_left(app: App) -> None:
    app.http.post("/api/live/m1/start")
    engine = app.engines[0]
    engine.gate.clear()
    for _ in range(20):
        app.say("m1")
    assert engine.asked.wait(5)
    ending = threading.Thread(target=app.live.shutdown)
    ending.start()
    engine.gate.set()
    ending.join(5)
    assert not ending.is_alive() and not app.gate.locked()
    assert len(engine.heard) < 20


def test_a_failed_start_says_why_and_leaves_room_for_the_next(app: App) -> None:
    app.next_engine.load = broken_load
    failed = app.http.post("/api/live/m1/start")
    assert (failed.status_code, failed.json()["error"]["code"]) == (400, "live_engine_failed")
    assert app.http.post("/api/live/m1/start").status_code == 200
    app.http.post("/api/live/m1/stop")


def test_a_reader_is_told_when_the_captions_break(app: App) -> None:
    app.http.post("/api/live/m1/start")
    app.engines[0].failures = 1000
    app.say("m1")
    wait_for(lambda: not app.gate.locked())
    (failed,) = app.events("m1")
    assert (failed["event"], failed["data"]["code"]) == ("failed", "live_engine_lost")


def test_a_stop_while_the_model_loads_does_not_wait_for_it(app: App) -> None:
    engine = app.next_engine
    engine.load = lambda: _wait_until_closed(engine)
    starting = threading.Thread(target=lambda: app.http.post("/api/live/m1/start"))
    starting.start()
    wait_for(app.gate.locked)
    assert app.http.post("/api/live/m1/stop").status_code == 200
    starting.join(5)
    assert not starting.is_alive() and not app.gate.locked()


def test_events_of_a_meeting_without_captions_are_an_error(app: App) -> None:
    assert app.http.get("/api/live/m1/events").status_code == 404


def _wait_until_closed(engine: FakeEngine) -> None:
    assert engine.closed.wait(5)


def _id(meeting: str) -> Any:
    return meeting
