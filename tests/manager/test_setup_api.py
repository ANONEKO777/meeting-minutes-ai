from __future__ import annotations

import threading
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.api.setup import Work, router
from backend.core.errors import AppError
from backend.manager.download import Cancelled
from backend.manager.folders import Folders
from backend.manager.hardware import Gpu, Hardware
from backend.manager.platforms import Platform
from backend.manager.registry import Registry, load
from tests.manager.support import Server, blob, serve

PC = Hardware(Platform.WIN_X64, Gpu("RTX 4090", 24564, "596.36"), 65536)
SILERO = "silero-vad-onnx-v6.2.3"
LLM = "qwen3.8-27b-ud-q4_k_s"


class Job:
    def __init__(self, job_id: str, work: Work) -> None:
        self.id = job_id
        self.cancel = threading.Event()
        self.seen: list[tuple[str, float, float]] = []
        self._end = ""
        self._thread = threading.Thread(target=self._run, args=(work,))
        self._thread.start()

    def _run(self, work: Work) -> None:
        try:
            work(self)
            self._end = "done"
        except Cancelled:
            self._end = "cancelled"
        except AppError as exc:
            self._end = exc.code

    def progress(self, step: str, fraction: float, overall: float) -> None:
        self.seen.append((step, fraction, overall))

    @property
    def finished(self) -> bool:
        return not self._thread.is_alive()

    def end(self) -> str:
        """`done`, `cancelled` or the code of the failure."""
        self._thread.join(20)
        return self._end


class Jobs:
    def __init__(self) -> None:
        self.started: dict[str, Job] = {}

    def start(self, work: Work) -> Job:
        job = Job(f"job-{len(self.started)}", work)
        self.started[job.id] = job
        return job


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
    app.include_router(router(folders, jobs.start, registry=shrunk(server), hardware=lambda: PC))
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
    assert reply["profile"]["id"] == "largest"
    assert reply["profile"]["uses_terms"] is True
    assert reply["profile"]["roles"]["live"] == "qwen3-asr-1.7b-q8_0"
    assert reply["folder"] == str(tmp_path / "data")
    assert len(reply["models"]) == 7
    for row in reply["models"]:
        assert row["state"] == "missing"
        assert row["size_bytes"] > 0
        assert row["license"]
        assert row["license_url"].startswith("https://")
        assert row["sources"]
    llama = models(client)["llama.cpp-b12068-win-cuda12.4"]
    assert "NVIDIA CUDA EULA" in llama["license"]
    assert server.ranges == []
    assert not (tmp_path / "data").exists()


def test_a_download_reports_its_progress_and_the_models_become_installed(
    client: TestClient, jobs: Jobs
) -> None:
    job = jobs.started[ask(client, SILERO, LLM)]

    assert job.end() == "done"
    assert {step for step, _, _ in job.seen} == {SILERO, LLM}
    assert job.seen[-1] == (LLM, 1.0, 1.0)
    installed = {key for key, row in models(client).items() if row["state"] == "installed"}
    assert installed == {SILERO, LLM}


def test_a_failure_ends_the_job_with_its_code_and_the_next_one_can_start(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    content = server.files.pop("silero_vad.onnx")
    assert jobs.started[ask(client, SILERO)].end() == "download_refused"

    server.files["silero_vad.onnx"] = content
    assert jobs.started[ask(client, SILERO)].end() == "done"


def test_a_second_request_for_a_model_waits_and_fetches_nothing_twice(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    server.pause_s = 0.01
    first, second = (jobs.started[ask(client, LLM)] for _ in range(2))

    assert (first.end(), second.end()) == ("done", "done")
    assert len(server.ranges) == 1


def test_a_cancel_ends_a_running_download_and_a_waiting_one(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    server.pause_s = 0.05
    first, second = (jobs.started[ask(client, LLM)] for _ in range(2))

    second.cancel.set()
    assert second.end() == "cancelled"
    first.cancel.set()
    assert first.end() == "cancelled"
    assert models(client)[LLM]["state"] == "missing"

    server.pause_s = 0
    assert jobs.started[ask(client, LLM)].end() == "done"


def test_a_page_that_is_loaded_again_finds_the_download_that_is_on(
    client: TestClient, jobs: Jobs, server: Server
) -> None:
    def active() -> str | None:
        return call(client, "/api/setup")[1]["active_download"]

    assert active() is None
    server.pause_s = 0.05
    job_id = ask(client, LLM)
    assert active() == job_id
    jobs.started[job_id].cancel.set()
    jobs.started[job_id].end()
    assert active() is None


@pytest.mark.parametrize("ids", [[], ["no-such-model"], ["llama.cpp-b12068-macos-metal"]])
def test_ids_this_computer_has_no_use_for_are_refused(client: TestClient, ids: list[str]) -> None:
    status, reply = call(client, "/api/setup/downloads", {"ids": ids})
    assert (status, reply["error"]["code"]) == (404, "unknown_model")
