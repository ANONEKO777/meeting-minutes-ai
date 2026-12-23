from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from backend.core.errors import AppError
from backend.live.server import TRANSCRIBE_PATH, EngineLost, SpeechServer, crispasr_command
from tests.live.sounds import speech
from tests.processes import runs

FAKE = Path(__file__).with_name("fake_server.py")
# The python.exe of a virtual environment on Windows is a launcher with another process id.
PYTHON = str(getattr(sys, "_base_executable", sys.executable))
CRASHES_IT = np.full(1600, 32767, dtype=np.int16)


def server_for(model: Path) -> SpeechServer:
    model.parent.mkdir(exist_ok=True)
    model.write_text("hello", "utf-8")
    return SpeechServer([PYTHON, str(FAKE), "-m", str(model)], model)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[SpeechServer]:
    server = server_for(tmp_path / "model.gguf")
    server.start()
    yield server
    server.close()


def test_it_answers_and_is_gone_after_close_with_the_audio_it_kept(server: SpeechServer) -> None:
    word, folder = server.recognize(speech(500)).split(" ", 1)
    assert word == "hello"
    assert (Path(folder) / "piece.wav").exists()
    pid = server.pid
    assert pid is not None and runs(pid)
    server.close()
    assert not runs(pid)
    assert not Path(folder).exists()


def test_a_crash_is_reported_and_a_new_start_answers_again(server: SpeechServer) -> None:
    with pytest.raises(EngineLost):
        server.recognize(CRASHES_IT)
    server.start()
    assert server.alive()
    assert server.recognize(speech(500)).startswith("hello")


def test_a_model_below_a_folder_with_a_chinese_name_opens(tmp_path: Path) -> None:
    server = server_for(tmp_path / "會議模型" / "model.gguf")
    server.start()
    try:
        assert server.recognize(speech(500)).startswith("hello")
    finally:
        server.close()


def test_a_program_that_ends_while_loading_is_a_failure_a_person_can_read(tmp_path: Path) -> None:
    server = server_for(tmp_path / "die-while-loading.gguf")
    with pytest.raises(AppError) as failure:
        server.start()
    assert failure.value.code == "live_engine_failed"


def test_a_missing_program_is_a_failure_a_person_can_read_and_leaves_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    server = SpeechServer([str(tmp_path / "nothing.exe")], tmp_path / "model.gguf")
    with pytest.raises(AppError) as failure:
        server.start()
    assert failure.value.code == "live_engine_failed"
    assert list(temp.iterdir()) == []


def test_another_program_on_this_computer_cannot_use_it(server: SpeechServer) -> None:
    port = _port_of(server)
    request = urllib.request.Request(f"http://127.0.0.1:{port}{TRANSCRIBE_PATH}", data=b"RIFF")
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 401


def _port_of(server: SpeechServer) -> int:
    ask = ["powershell", "-NoProfile", "-Command"]
    find = f"(Get-NetTCPConnection -State Listen -OwningProcess {server.pid}).LocalPort"
    if sys.platform != "win32":
        pytest.skip("reads the port the Windows way")
    return int(subprocess.run([*ask, find], capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(
    sys.platform != "win32", reason="backend/core/process_guard.py covers macOS and Linux"
)
def test_a_killed_backend_takes_the_program_with_it(tmp_path: Path) -> None:
    model = tmp_path / "model.gguf"
    model.write_text("hello", "utf-8")
    code = (
        "import sys, time; from pathlib import Path;"
        "from backend.live.server import SpeechServer;"
        f"s = SpeechServer([{PYTHON!r}, {str(FAKE)!r}, '-m', {str(model)!r}],"
        f" Path({str(model)!r}));"
        "s.start(); print(s.pid, flush=True); time.sleep(60)"
    )
    backend = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, cwd=Path(__file__).parents[2]
    )
    assert backend.stdout is not None
    pid = int(backend.stdout.readline())
    assert runs(pid)
    backend.kill()
    backend.wait()
    deadline = time.monotonic() + 5
    while runs(pid):
        assert time.monotonic() < deadline, "the speech program outlived the backend"
        time.sleep(0.05)


def test_the_program_is_told_the_names_at_the_start() -> None:
    program, model = Path("crispasr"), Path("m.gguf")
    command = crispasr_command(program, model, terms=("钟小明", "Jira"))
    assert command[command.index("--context") + 1] == "钟小明,Jira"
    assert "--context" not in crispasr_command(program, model)
