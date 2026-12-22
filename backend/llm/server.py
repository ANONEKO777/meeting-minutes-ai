"""Start llama-server for the length of a `with` block. The build (CUDA, Metal, Vulkan or CPU) is
the caller's choice: it hands over the program, and every build takes the same options."""

from __future__ import annotations

import http.client
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from backend.core import process_guard
from backend.core.errors import AppError
from backend.core.ports import Cancelled
from backend.llm.client import LlamaClient

HOST = "127.0.0.1"
_START_TIMEOUT_S = 300.0
_NO_WINDOW = 0x08000000


@dataclass(frozen=True, slots=True)
class LlamaSetup:
    exe: Path
    gguf: Path
    log_path: Path
    context_tokens: int = 8192
    extra_args: tuple[str, ...] = ()


class LlamaServer:
    def __init__(self, setup: LlamaSetup, cancel: threading.Event) -> None:
        self._setup, self._cancel = setup, cancel
        self._child: subprocess.Popen[bytes] | None = None
        self._family = process_guard.make_guard()
        """The program and what it starts, ended with the block."""
        self._api_key = secrets.token_urlsafe(32)
        self._port = 0
        self.pid = 0

    def client(self) -> LlamaClient:
        return LlamaClient(HOST, self._port, self._api_key, self._cancel)

    def __enter__(self) -> LlamaServer:
        setup = self._setup
        if not setup.exe.is_file():
            raise AppError("llm_program_missing", "找不到整理會議紀錄的程式，請重新下載。")
        if not setup.gguf.is_file():
            raise AppError("llm_model_missing", "找不到整理會議紀錄的模型，請重新下載。")
        if self._cancel.is_set():
            raise Cancelled
        self._port = _free_port()
        # The number of layers on the graphics card is left out: llama.cpp then puts there what
        # fits, and nothing without a card. "--load-mode none" copies the model through a small
        # buffer; mapping the file kept all of it in memory beside the copy on the card. One
        # request at a time makes a store of old prompts useless. The key goes in the environment
        # because other programs can read a command line.
        command = [
            str(setup.exe), "-m", str(setup.gguf), "--host", HOST, "--port", str(self._port),
            "-c", str(setup.context_tokens), "-np", "1", "--cache-ram", "0", "--load-mode", "none",
            "--no-webui", *setup.extra_args,
        ]  # fmt: skip
        setup.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with setup.log_path.open("wb") as sink:
                child = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=sink,
                    stderr=subprocess.STDOUT,
                    creationflags=_NO_WINDOW if sys.platform == "win32" else 0,
                    env={**os.environ, "LLAMA_API_KEY": self._api_key},
                )
            self._child = child
            process_guard.adopt(child)
            self._family.adopt(child)
        except OSError as exc:
            raise AppError("llm_start_failed", "整理會議紀錄的程式無法啟動。") from exc
        self.pid = child.pid
        try:
            self._wait_until_ready(child)
        except BaseException:
            self._end()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._end()

    def _end(self) -> None:
        """Returns when the program is gone, which is when its memory is free."""
        self._family.close()
        if self._child is not None:
            self._child.kill()
            self._child.wait()

    def _wait_until_ready(self, child: subprocess.Popen[bytes]) -> None:
        deadline = time.monotonic() + _START_TIMEOUT_S
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise AppError(
                    "llm_start_failed",
                    "整理會議紀錄的模型載入失敗，可能是記憶體或顯示卡記憶體不足。",
                )
            if _healthy(self._port):
                return
            if self._cancel.wait(0.2):
                raise Cancelled
        raise AppError("llm_start_failed", "整理會議紀錄的模型載入太久，已經停止。")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def _healthy(port: int) -> bool:
    connection = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()
