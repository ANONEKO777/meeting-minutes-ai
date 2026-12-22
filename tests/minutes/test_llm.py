from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.core.ports import Cancelled
from backend.llm.client import LlamaClient, LlmError, ReplyError
from backend.llm.process_guard import guard
from backend.llm.server import LlamaServer, LlamaSetup

PROGRAM = Path(__file__).with_name("fake_llama.py")
ROOT = Path(__file__).parents[2]


def setup(folder: Path, say: str) -> LlamaSetup:
    """llama-server is one program file, so a script stands in for it."""
    model = folder / "model.gguf"
    model.touch()
    if sys.platform == "win32":
        exe = folder / "llama-server.bat"
        exe.write_text(f'@"{sys.executable}" "{PROGRAM}" %*\n', "utf-8")
    else:
        exe = folder / "llama-server"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{PROGRAM}" "$@"\n', "utf-8")
        exe.chmod(0o755)
    return LlamaSetup(exe, model, folder / "log.txt", extra_args=("--say", say))


def until(holds: Callable[[], bool], seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if holds():
            return True
        time.sleep(0.05)
    return False


def events(folder: Path) -> str:
    path = folder / "events"
    return path.read_text("utf-8") if path.exists() else ""


def runs(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
        return str(pid).encode() in listed
    return subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode == 0


def server_pid(folder: Path) -> int:
    assert until(lambda: "pid" in events(folder))
    return int(events(folder).split()[1])


def ask(client: LlamaClient) -> str:
    return client(
        [{"role": "user", "content": "請寫摘要"}], schema={}, max_tokens=10, temperature=0.0
    )


def test_a_server_answers_and_ends_with_its_block(tmp_path: Path) -> None:
    with LlamaServer(setup(tmp_path, "answer"), threading.Event()) as server:
        assert ask(server.client()) == '{"summary": "好"}'
        pid = server_pid(tmp_path)
        assert runs(pid)
    assert until(lambda: not runs(pid))


def test_cancel_in_the_middle_of_a_request_hangs_up(tmp_path: Path) -> None:
    cancel = threading.Event()
    with LlamaServer(setup(tmp_path, "nothing"), cancel) as server:

        def stop_when_asked() -> None:
            until(lambda: "asked" in events(tmp_path))
            cancel.set()

        threading.Thread(target=stop_when_asked).start()
        began = time.monotonic()
        with pytest.raises(Cancelled):
            ask(server.client())
        assert time.monotonic() - began < 5
        assert until(lambda: "hung up" in events(tmp_path))


def test_cancel_while_the_model_loads(tmp_path: Path) -> None:
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(Cancelled), LlamaServer(setup(tmp_path, "never ready"), cancel):
        pass


def test_a_server_that_ends_at_once_is_a_failure_a_person_can_read(tmp_path: Path) -> None:
    with (
        pytest.raises(AppError) as failure,
        LlamaServer(setup(tmp_path, "exit"), threading.Event()),
    ):
        pass
    assert failure.value.code == "llm_start_failed"


def test_a_missing_model_is_a_failure_a_person_can_read(tmp_path: Path) -> None:
    wanted = setup(tmp_path, "answer")
    wanted.gguf.unlink()
    with pytest.raises(AppError) as failure, LlamaServer(wanted, threading.Event()):
        pass
    assert failure.value.code == "llm_model_missing"


@pytest.mark.parametrize(("say", "error"), [("too long", LlmError), ("cut", ReplyError)])
def test_a_refused_and_a_cut_reply_are_told_apart(
    tmp_path: Path, say: str, error: type[Exception]
) -> None:
    with (
        LlamaServer(setup(tmp_path, say), threading.Event()) as server,
        pytest.raises(error),
    ):
        ask(server.client())


@pytest.mark.skipif(sys.platform != "win32", reason="only a job object outlives its owner's death")
def test_the_server_dies_when_its_owner_is_killed(tmp_path: Path) -> None:
    wanted = setup(tmp_path, "answer")
    script = (
        "import os, sys, threading; from pathlib import Path\n"
        "from backend.llm.server import LlamaServer, LlamaSetup\n"
        "exe, gguf, log = map(Path, sys.argv[1:])\n"
        "with LlamaServer(LlamaSetup(exe, gguf, log), threading.Event()):\n"
        "    os.kill(os.getpid(), 9)\n"
    )
    paths = [str(wanted.exe), str(wanted.gguf), str(wanted.log_path)]
    subprocess.run([sys.executable, "-c", script, *paths], cwd=ROOT, timeout=60)
    pid = server_pid(tmp_path)
    assert until(lambda: not runs(pid))


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_closing_the_guard_ends_the_child(platform: str) -> None:
    if platform == "win32" and sys.platform != "win32":
        pytest.skip("Windows only")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    guard(child, platform).close()
    assert child.poll() is not None
