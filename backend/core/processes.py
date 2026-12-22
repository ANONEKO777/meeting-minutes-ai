"""Running a program to its end, with cancel and a time limit. ffmpeg and the engines use it."""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.core import process_guard
from backend.core.ports import Cancelled

_POLL_S = 0.1
_END_WAIT_S = 5.0
_TAIL_LINES = 12


@dataclass(frozen=True, slots=True)
class Ended:
    code: int
    stdout: str
    tail: str
    """The last lines of stderr."""


class TimedOut(Exception):
    pass


def run(
    command: Sequence[str],
    *,
    timeout_s: float,
    cancel: threading.Event | None = None,
    folder: Path | None = None,
    on_line: Callable[[str], None] | None = None,
) -> Ended:
    """`on_line` gets each line of stderr. Raises `Cancelled`, `TimedOut`, or `OSError` when the
    program cannot start. The program is gone when this returns or raises."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    child = subprocess.Popen(
        list(command),
        cwd=folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    process_guard.adopt(child)
    out: list[bytes] = []
    lines: queue.Queue[bytes | None] = queue.Queue()

    def read_out() -> None:
        assert child.stdout is not None
        out.append(child.stdout.read())

    def read_err() -> None:
        assert child.stderr is not None
        for raw in child.stderr:
            lines.put(raw)
        lines.put(None)

    readers = [threading.Thread(target=read, daemon=True) for read in (read_out, read_err)]
    for reader in readers:
        reader.start()
    tail: deque[str] = deque(maxlen=_TAIL_LINES)
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled
            if time.monotonic() > deadline:
                raise TimedOut
            try:
                raw = lines.get(timeout=_POLL_S)
            except queue.Empty:
                continue
            if raw is None:
                break
            if line := raw.decode("utf-8", errors="backslashreplace").rstrip():
                tail.append(line)
                if on_line is not None:
                    on_line(line)
        code = child.wait(timeout=max(_END_WAIT_S, deadline - time.monotonic()))
    except subprocess.TimeoutExpired as exc:
        raise TimedOut from exc
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=_END_WAIT_S)
        for reader in readers:
            reader.join(timeout=_END_WAIT_S)
        for pipe in (child.stdout, child.stderr):
            if pipe is not None:
                pipe.close()
    stdout = b"".join(out).decode("utf-8", errors="replace")
    return Ended(code, stdout, " | ".join(tail))
