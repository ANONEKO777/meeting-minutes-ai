"""One service per data folder.

A second service would take a meeting that is being processed as left over from a dead one. The
operating system frees the lock when the process ends, however it ends.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import BinaryIO

from backend.core.errors import AppError

LOCK_FILE = "service.lock"
WAIT_S = 3.0
"""How long to wait for a service that is still ending to let go."""
_POLL_S = 0.1


def try_lock(fd: int) -> bool:
    """Lock the first byte of an open file until it is closed. False when another process, or
    another open of the file, holds it."""
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


class DataFolderLock:
    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle

    @classmethod
    def acquire(cls, folder: Path, wait_s: float = WAIT_S) -> DataFolderLock:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o666)
        except OSError as exc:
            raise AppError(
                "data_folder_unusable", f"無法使用資料夾「{folder}」：{exc.strerror or exc}"
            ) from exc
        handle = os.fdopen(fd, "r+b")
        deadline = time.monotonic() + wait_s
        while not try_lock(handle.fileno()):
            if time.monotonic() >= deadline:
                handle.close()
                raise AppError("data_folder_in_use", f"另一個程式正在使用資料夾「{folder}」。")
            time.sleep(_POLL_S)
        return cls(handle)

    def release(self) -> None:
        self._handle.close()
