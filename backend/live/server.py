"""One speech program that keeps its model loaded and answers short pieces over HTTP.

CrispASR and whisper.cpp both have such a server, with the same `--host`, `--port`, `/health` and
OpenAI style transcription request, so this class does not know which one it runs."""

from __future__ import annotations

import http.client
import io
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import numpy as np

from backend.core import process_guard
from backend.core.errors import AppError
from backend.live.audio import BYTES_PER_SAMPLE, SAMPLE_RATE, Samples

Family = Literal["qwen3", "whisper"]
"""The kind of model, as CrispASR names it."""
TRANSCRIBE_PATH = "/v1/audio/transcriptions"
_LOAD_TIMEOUT_S = 180.0
_REQUEST_TIMEOUT_S = 60.0
_SCRATCH = "meeting-live-"
_LEFT_BEHIND_S = 86_400.0
_BOUNDARY = "meeting-minutes-piece"

log = logging.getLogger(__name__)


class EngineLost(Exception):
    """The program died, hung or answered with an error. Starting it again may help."""


def crispasr_command(
    binary: Path,
    model: Path,
    *,
    family: Family = "qwen3",
    gpu: bool = True,
    terms: Sequence[str] = (),
) -> list[str]:
    """`terms` stay the same until the program ends. The server takes them only here: `prompt` of a
    request is for whisper alone, and `hotwords` puts an English sentence around them that nobody
    measured."""
    # `-l auto` would download a language model and add its time to every piece.
    command = [str(binary), "--server", "--backend", family, "-m", str(model), "-l", "zh"]
    if not gpu:
        command += ["--gpu-backend", "cpu"]
    if terms:
        command += ["--context", ",".join(terms)]
    return command


class SpeechServer:
    def __init__(self, command: Sequence[str], model: Path) -> None:
        self._model = model
        # On Windows neither program opens a model below a folder with a non-ASCII name, but both
        # open a plain name in their working folder, whatever that folder is called.
        self._folder = None if str(model).isascii() else model.parent
        self._command = [
            model.name if self._folder and part == str(model) else part for part in command
        ]
        self._key = secrets.token_urlsafe(24)
        self._port = 0
        self._process: subprocess.Popen[bytes] | None = None
        self._scratch: Path | None = None
        self._closed = threading.Event()

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        """Load the model and return when the program answers. Ends an earlier run first."""
        self._end()
        self._scratch = _private_scratch()
        self._port = _free_port()
        # CrispASR writes every piece to its temp folder for a moment. In a folder of its own, a
        # piece it leaves behind when it dies is removed with the folder.
        scratch = str(self._scratch)
        environment = {
            **os.environ,
            "TMP": scratch,
            "TEMP": scratch,
            "CRISPASR_SCRATCH_DIR": scratch,
            "CRISPASR_API_KEYS": self._key,
        }
        try:
            with (self._scratch / "log.txt").open("wb") as output:
                self._process = subprocess.Popen(
                    [*self._command, "--host", "127.0.0.1", "--port", str(self._port)],
                    cwd=self._folder,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
        except OSError as error:
            raise self._failed(str(error)) from error
        process_guard.adopt(self._process)
        deadline = time.monotonic() + _LOAD_TIMEOUT_S
        while not self._healthy():
            if self._closed.is_set():
                self._end()
                raise EngineLost("closed while loading")
            if self._process.poll() is not None or time.monotonic() > deadline:
                raise self._failed(f"exit code {self._process.poll()}")
            time.sleep(0.05)
        # The first piece after a load takes up to fifteen times as long as the next ones, and no
        # one should wait for it in a meeting.
        self.recognize(np.zeros(SAMPLE_RATE, dtype=np.int16))

    def recognize(self, samples: Samples) -> str:
        status, body = self._request("POST", TRANSCRIBE_PATH, _form(samples), _REQUEST_TIMEOUT_S)
        if status != 200:
            raise EngineLost(f"HTTP {status}: {body[:200]!r}")
        try:
            return str(json.loads(body)["text"]).strip()
        except (ValueError, KeyError, TypeError) as error:
            raise EngineLost(f"unreadable answer: {body[:200]!r}") from error

    def close(self) -> None:
        """End the program and wait until it is gone, which is when its GPU memory is free. Safe
        from another thread: a request that is waiting then fails with `EngineLost`."""
        self._closed.set()
        self._end()

    def _end(self) -> None:
        if self._process is not None:
            self._process.kill()
            self._process.wait()
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)

    def _healthy(self) -> bool:
        try:
            # Windows takes two seconds to refuse a port nobody listens on yet.
            return self._request("GET", "/health", b"", 0.3)[0] == 200
        except EngineLost:
            return False

    def _request(self, method: str, path: str, body: bytes, timeout_s: float) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout_s)
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}",
        }
        try:
            connection.request(method, path, body, headers)
            answer = connection.getresponse()
            return answer.status, answer.read()
        except (OSError, http.client.HTTPException) as error:
            raise EngineLost(repr(error)) from error
        finally:
            connection.close()

    def _failed(self, reason: str) -> AppError:
        output = self._scratch / "log.txt" if self._scratch else None
        tail = output.read_bytes()[-2000:].decode("utf-8", "replace") if output else ""
        log.error("the speech program did not start: %s\n%s", reason, tail)
        self._end()
        return AppError(
            "live_engine_failed",
            "即時字幕的辨識程式無法啟動。錄音不受影響，結束後仍可產生逐字稿。",
            status=500,
        )


def _private_scratch() -> Path:
    """A folder only this account can open, with an ASCII path because CrispASR asks Windows for
    the temp folder in the system code page."""
    temp = Path(tempfile.gettempdir())
    base = temp if sys.platform != "win32" or str(temp).isascii() else Path(temp.anchor)
    for old in base.glob(f"{_SCRATCH}*"):
        # Only a killed backend leaves one. A folder in use changes with every piece.
        if time.time() - old.stat().st_mtime > _LEFT_BEHIND_S:
            shutil.rmtree(old, ignore_errors=True)
    return Path(tempfile.mkdtemp(prefix=_SCRATCH, dir=base))


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _form(samples: Samples) -> bytes:
    sound = io.BytesIO()
    with wave.open(sound, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(BYTES_PER_SAMPLE)
        writer.setframerate(SAMPLE_RATE)
        writer.writeframes(samples.astype("<i2").tobytes())
    disposition = 'Content-Disposition: form-data; name="{}"'
    fields = {"response_format": "json", "temperature": "0"}
    parts = [
        f"--{_BOUNDARY}\r\n{disposition.format(name)}\r\n\r\n{value}\r\n"
        for name, value in fields.items()
    ]
    head = (
        "".join(parts)
        + f'--{_BOUNDARY}\r\n{disposition.format("file")}; filename="piece.wav"\r\n'
        + "Content-Type: audio/wav\r\n\r\n"
    )
    return head.encode() + sound.getvalue() + f"\r\n--{_BOUNDARY}--\r\n".encode()
