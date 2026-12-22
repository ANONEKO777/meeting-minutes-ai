"""Tie the speech program to this process, so a killed backend leaves nothing on the GPU.

A short copy of the subtitle project's `core/process_guard.py`. It goes away when
`backend/core/process_guard.py` lands: that one also covers a killed backend on macOS and Linux,
where this one only covers a normal exit."""

from __future__ import annotations

import atexit
import ctypes
import subprocess
import sys
from functools import cache
from typing import Any

_KILL_ON_CLOSE = 0x2000
_EXTENDED_LIMITS = 9


class _Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit Windows. Only the flags are set."""

    _fields_ = [
        ("times", ctypes.c_int64 * 2),
        ("flags", ctypes.c_uint32),
        ("rest", ctypes.c_uint8 * 124),
    ]


@cache
def _job() -> tuple[Any, int]:
    """One job for the whole process. Windows closes its handle when this process ends, however
    it ends, and that kills everything in the job."""
    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownVariableType, reportUnknownMemberType]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    job = kernel32.CreateJobObjectW(None, None)
    limits = _Limits(flags=_KILL_ON_CLOSE)
    if not job or not kernel32.SetInformationJobObject(
        job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        raise OSError(ctypes.get_last_error(), "cannot make the job object")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]
    return kernel32, job


def adopt(process: subprocess.Popen[bytes]) -> None:
    if sys.platform != "win32":
        atexit.register(process.kill)
        return
    kernel32, job = _job()
    handle = int(process._handle)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownArgumentType, reportUnknownMemberType, reportPrivateUsage]
    if not kernel32.AssignProcessToJobObject(job, handle):
        raise OSError(ctypes.get_last_error(), "cannot add the program to the job object")
