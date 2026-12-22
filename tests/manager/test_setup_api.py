from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.api.setup import JobEvents, router
from backend.core.errors import AppError
from backend.manager.folders import Folders
from backend.manager.hardware import Gpu, Hardware
from backend.manager.platforms import Platform
from backend.manager.registry import Registry, load
from tests.manager.support import Server, blob, serve

PC = Hardware(Platform.WIN_X64, Gpu("RTX 4090", 24564, "596.36"), 65536)
SILERO = "silero-vad-onnx-v6.2.3"
LLM = "qwen3-8b-q4_k_m"


class Job:
    def __init__(self) -> None:
        self.events: list[tuple[str, Mapping[str, object]]] = []
        self.cancel = threading.Event()
        self.thread = threading.Thread()

    def publish(self, event: str, data: Mapping[str, object]) -> None:
        self.events.append((event, data))

    def names(self) -> list[str]:
        self.thread.join(20)
        assert not self.thread.is_alive()
        return [name for name, _ in self.events]


class Jobs:
    def __init__(self) -> None:
        self.started: dict[str, Job] = {}

    def start(self, run: Callable[[JobEvents, threading.Event], None]) -> str:
        job, job_id = Job(), f"job-{len(self.started)}"
        self.started[job_id] = job
        job.thread = threading.Thread(target=run, args=(job, job.cancel))
        job.thread.start()
        return job_id


@pytest.fixture
def server() -> Generator[Server]:
    with serve() as running:
        yield running


@pytest.fixture
def jobs() -> Jobs:
    return Jobs()


def shrunk(server: Server) -> Registry:
    """The shipped registry with the two models under test replaced by small files on `server`."""
    table = load()
    data = {SILERO: blob(300_000), LLM: blob(3_000_000, 2)}
    models = tuple(
        model.model_copy(update={"files": (server.file(model.paths[0], data[model.id]),)})
        if model.id in data
        else model
        for model in table.models
    )
    return table.model_copy(update={"models": models})


@pytest.fixture
def client(server: Server, jobs: Jobs, tmp_path: Path) -> TestClient:
    app = FastAPI()

    def say(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AppError)
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, exc.status)

    app.add_exception_handler(AppError, say)
    folders = Folders(tmp_path / "data")
    app.include_router(router(folders, jobs, registry=shrunk(server), hardware=lambda: PC))
    return TestClient(app)


def call(client: TestClient, path: str, body: object = None) -> tuple[int, dict[str, Any]]:
    method = "GET" if body is None else "POST"
    reply = cast(Any, client).request(method, path, json=body)
    return reply.status_code, reply.json()


def models(client: TestClient) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in call(client, "/api/setup")[1]["models"]}


def ask(client: TestClient, *ids: str) -> str:
    status, reply = call(client, "/api/setup/downloads", {"ids": list(ids)})
    assert status == 200, reply
    return reply["job_id"]


def test_size_licence_and_source_are_shown_before_anything_is_fetched(
    client: TestClient, server: Server, tmp_path: Path
) -> None:
    _, reply = call(client, "/api/setup")

    assert reply["hardware"]["gpu_name"] == "RTX 4090"
    assert reply["hardware"]["vram_bytes"] == 24564 * 2**20
    assert reply["profile"]["id"] == "large"
    assert reply["profile"]["roles"]["live"] == "whisper-large-v3-turbo"
    assert reply["folder"] == str(tmp_path / "data")
    assert len(reply["models"]) == 8
    for row in reply["models"]:
        assert row["state"] == "missing"
        assert row["size_bytes"] > 0
        assert row["license"]
        assert row["license_url"].startswith("https://")
        assert row["sources"]
    whisper = models(client)["whispercpp-b5454-win-cuda12.4"]
    assert "NVIDIA CUDA EULA" in whisper["license"]
    assert server.ranges == []
    assert not (tmp_path / "data").exists()


def test_a_download_reports_its_progress_and_the_models_become_installed(
    client: TestClient, jobs: Jobs
) -> None:
    job = jobs.started[ask(client, SILERO, LLM)]

    names = job.names()

    assert names[-1] == "done"
    assert names.count("done") == 1
    progress = [data for name, data in job.events if name == "progress"]
    assert {data["step"] for data in progress} == {SILERO, LLM}
    assert all(set(data) == {"step", "fraction", "overall"} for data in progress)
    assert progress[-1]["overall"] == 1.0
    installed = {key for key, row in models(client).items() if row["state"] == "installed"}
    assert installed == {SILERO, LLM}


def test_a_failure_ends_the_job_with_its_code_and_the_next_one_can_start(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    content = server.files.pop("silero_vad.onnx")
    failed = jobs.started[ask(client, SILERO)]
    assert failed.names()[-1] == "failed"
    assert failed.events[-1][1]["code"] == "download_refused"

    server.files["silero_vad.onnx"] = content
    assert jobs.started[ask(client, SILERO)].names()[-1] == "done"


def test_a_second_download_waits_its_turn_and_a_cancel_makes_room(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    server.pause_s = 0.05
    first = jobs.started[ask(client, LLM)]

    status, second = call(client, "/api/setup/downloads", {"ids": [SILERO]})
    assert (status, second["error"]["code"]) == (409, "download_running")

    first.cancel.set()
    assert first.names()[-1] == "cancelled"
    assert models(client)[LLM]["state"] == "missing"
    server.pause_s = 0
    assert jobs.started[ask(client, LLM)].names()[-1] == "done"


@pytest.mark.parametrize("ids", [[], ["no-such-model"], ["llama.cpp-b12068-macos-metal"]])
def test_ids_this_computer_has_no_use_for_are_refused(client: TestClient, ids: list[str]) -> None:
    status, reply = call(client, "/api/setup/downloads", {"ids": ids})
    assert (status, reply["error"]["code"]) == (404, "unknown_model")
