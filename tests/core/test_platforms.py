"""Each branch for an operating system is chosen by a value, so all of them run on this one.
What needs the real system is marked, and runs only there."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from backend.core import audio, parent_watch
from backend.core.data_lock import DataFolderLock
from backend.core.errors import AppError
from backend.core.process_guard import RememberedChildren, make_guard
from backend.engines.paths import launch, work_base, work_folder
from backend.main import default_user_data

ROOT = Path(__file__).parents[2]
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.mark.parametrize("system", ["win32", "darwin", "linux"])
def test_closing_the_guard_ends_every_child(system: str) -> None:
    if system == "win32" and sys.platform != "win32":
        pytest.skip("job objects exist on Windows only")
    guard = make_guard(system)
    children = [subprocess.Popen(SLEEP) for _ in range(2)]
    for child in children:
        guard.adopt(child)
    assert all(child.poll() is None for child in children)
    guard.close()
    for child in children:
        child.wait(timeout=10)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot ignore a termination")
def test_a_child_that_ignores_the_request_to_end_is_killed() -> None:
    stubborn = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)"
    code = f"{stubborn}; print('ready', flush=True); time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert child.stdout is not None
    child.stdout.readline()
    guard = RememberedChildren()
    guard.adopt(child)
    guard.close()
    assert child.wait(timeout=10) != 0


def test_the_shell_is_watched_where_nothing_else_ends_the_backend() -> None:
    env = {parent_watch.PARENT_PID_ENV: "4242"}
    assert parent_watch.parent_pid(env, "darwin") == 4242
    assert parent_watch.parent_pid(env, "linux") == 4242
    assert parent_watch.parent_pid(env, "win32") is None
    for bad in ("", "abc", "0", "1", "-5", str(2**31)):
        assert parent_watch.parent_pid({parent_watch.PARENT_PID_ENV: bad}, "linux") is None


def test_the_backend_is_told_once_when_the_shell_is_gone() -> None:
    gone = threading.Event()
    answers = iter([True, True, False])
    thread = parent_watch.watch(7, gone.set, alive=lambda _: next(answers), every_s=0.01)
    assert gone.wait(5)
    thread.join(5)
    assert not thread.is_alive()


@pytest.mark.parametrize(
    ("system", "env", "expected"),
    [
        ("win32", {"LOCALAPPDATA": "/local"}, "/local/meeting-minutes-ai"),
        ("darwin", {}, "/home/a/Library/Application Support/meeting-minutes-ai"),
        ("linux", {}, "/home/a/.local/share/meeting-minutes-ai"),
        ("linux", {"MMA_USER_DATA": "/elsewhere"}, "/elsewhere"),
    ],
)
def test_where_the_data_is_kept(system: str, env: dict[str, str], expected: str) -> None:
    assert default_user_data(env, system, Path("/home/a")) == Path(expected)


def test_ffmpeg_is_looked_for_where_each_system_keeps_it(tmp_path: Path) -> None:
    given, path, brew = (tmp_path / name for name in ("given", "path", "brew"))
    for folder in (given, path, brew):
        folder.mkdir()
        for name in ("ffmpeg", "ffmpeg.exe"):
            (folder / name).write_bytes(b"")
            (folder / name).chmod(0o755)

    def find(tool_dir: Path | None, system: str, **env: str) -> Path:
        found = {"PATHEXT": ".EXE", "PATH": "", **env}
        return audio.find_tool("ffmpeg", tool_dir, env=found, system=system, homebrew=[str(brew)])

    assert find(given, "win32", PATH=str(path)) == given / "ffmpeg.exe"
    assert find(None, "win32", PATH=str(path)) == path / "ffmpeg.exe"
    assert find(None, "linux", PATH=str(path)) == path / "ffmpeg"
    assert find(None, "linux", PATH=str(path), MMA_FFMPEG_DIR=str(given)) == given / "ffmpeg"
    assert find(None, "darwin", PATH=str(path)) == path / "ffmpeg"
    assert find(None, "darwin") == brew / "ffmpeg"
    for system in ("win32", "linux"):
        with pytest.raises(AppError) as missing:
            find(None, system, PATH=os.curdir)
        assert missing.value.code == "ffmpeg_missing"


def test_models_in_a_folder_with_a_chinese_name(tmp_path: Path) -> None:
    folder = tmp_path / "模型"
    files = [folder / "a" / "model.gguf", folder / "b" / "aligner.gguf"]
    on_windows = launch(files, "win32")
    assert on_windows is not None
    assert on_windows.folder == folder
    assert [folder / name for name in on_windows.names] == files
    assert all(name.isascii() and ".." not in name for name in on_windows.names)
    elsewhere = launch(files, "darwin")
    assert elsewhere is not None
    assert (elsewhere.folder, elsewhere.names) == (None, tuple(map(str, files)))
    assert launch([tmp_path / "模型.gguf"], "win32") is None


def test_work_files_avoid_a_temp_folder_a_windows_engine_cannot_open(tmp_path: Path) -> None:
    named = tmp_path / "使用者" / "Temp"
    assert work_base(named, "win32") == Path(named.anchor)
    assert work_base(named, "linux") == named
    assert work_base(tmp_path, "win32") == tmp_path


def test_the_work_folder_is_gone_afterwards() -> None:
    with work_folder() as work:
        (work / "c00000.wav").write_bytes(b"sound of a meeting")
        assert str(work).isascii()
    assert not work.exists()


def test_one_service_for_one_data_folder(tmp_path: Path) -> None:
    held = DataFolderLock.acquire(tmp_path / "資料")
    with pytest.raises(AppError) as refused:
        DataFolderLock.acquire(tmp_path / "資料", wait_s=0)
    assert refused.value.code == "data_folder_in_use"
    held.release()
    DataFolderLock.acquire(tmp_path / "資料", wait_s=0).release()


HOLD = """
import sys, time
from pathlib import Path
from backend.core.data_lock import DataFolderLock
held = DataFolderLock.acquire(Path(sys.argv[1]))
print("held", flush=True)
time.sleep(60)
"""
ADOPT = """
import subprocess, sys, time
from backend.core import process_guard
process_guard.stop_children_on_signals()
engine = subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]], stdout=subprocess.PIPE)
process_guard.adopt(engine)
print(engine.stdout.readline().decode().strip(), flush=True)
time.sleep(60)
"""
SHELL = """
import os, subprocess, sys
env = {**os.environ, "MMA_PARENT_PID": str(os.getpid())}
command = [sys.executable, "-m", "backend.main", "--user-data", sys.argv[1]]
backend = subprocess.Popen(command, env=env, stdout=subprocess.PIPE)
print(backend.stdout.readline().decode().split()[0], flush=True)
os.kill(os.getpid(), 9)
"""


def start(code: str, *args: str) -> subprocess.Popen[str]:
    command = [sys.executable, "-c", code, *args]
    return subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True)


def test_an_engine_ends_with_the_backend(tmp_path: Path) -> None:
    """A hard kill on Windows, SIGTERM elsewhere. The engine holds a lock while it lives."""
    backend = start(ADOPT, HOLD, str(tmp_path))
    assert backend.stdout is not None
    assert backend.stdout.readline() == "held\n"
    with pytest.raises(AppError):
        DataFolderLock.acquire(tmp_path, wait_s=0)
    backend.terminate()
    backend.communicate(timeout=10)
    DataFolderLock.acquire(tmp_path, wait_s=10).release()


@pytest.mark.skipif(sys.platform == "win32", reason="the shell's job object does this on Windows")
def test_the_backend_ends_after_its_shell_was_killed(tmp_path: Path) -> None:
    shell = start(SHELL, str(tmp_path))
    assert shell.stdout is not None
    assert shell.stdout.readline() == "READY\n"
    shell.wait(timeout=10)
    DataFolderLock.acquire(tmp_path, wait_s=20).release()
