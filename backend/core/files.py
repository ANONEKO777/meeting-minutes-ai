"""Files that are whole or absent: written beside their place, flushed, then renamed into it."""

from __future__ import annotations

import errno
import os
import time
import uuid
from pathlib import Path

from backend.core.errors import AppError

_REPLACE_DELAYS_S = (0.02, 0.05, 0.1, 0.2, 0.4)
_WINDOWS_DISK_FULL = frozenset({39, 112})


def replace(src: Path, dst: Path) -> None:
    """Windows refuses to replace a file that a program has open, often only for a moment."""
    for delay in _REPLACE_DELAYS_S:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(src, dst)


def flush_to_disk(path: Path) -> None:
    with path.open("rb+") as handle:
        os.fsync(handle.fileno())


def write_file(path: Path, data: bytes) -> None:
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_file(path: Path) -> bytes:
    """Windows refuses to open a file at the moment it is replaced."""
    for delay in _REPLACE_DELAYS_S:
        try:
            return path.read_bytes()
        except PermissionError:
            time.sleep(delay)
    return path.read_bytes()


def os_failure(exc: OSError) -> AppError:
    if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _WINDOWS_DISK_FULL:
        return AppError("disk_full", "磁碟空間不足，請清出空間後再試一次。", status=507)
    if isinstance(exc, PermissionError):
        return AppError(
            "file_in_use", "檔案正被其他程式使用，或沒有權限，請稍後再試一次。", status=409
        )
    return AppError("file_error", f"讀寫檔案時發生錯誤：{exc.strerror or exc}", status=500)
