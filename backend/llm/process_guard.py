"""End llama-server together with this process.

A small copy of the subtitle project's `core/process_guard.py`, because this branch was written
beside the one that brings that file to `backend/core/`. Replace it with that one after the merge.

Windows closes a job object's handle when its owner dies for any reason, and kills what is in the
job. macOS and Linux have no such thing: a normal exit stops the child here, and after a SIGKILL
the shell has to signal the process group, which the child shares.
"""

from __future__ import annotations

import atexit
import ctypes
import subprocess
import sys
from typing import Any, Protocol

_EXTENDED_LIMIT_INFORMATION = 9
_KILL_ON_JOB_CLOSE = 0x2000
_TERMINATE_AND_SET_QUOTA = 0x0101
_STOP_WAIT_S = 5.0


class Guard(Protocol):
    def close(self) -> None:
        """Stop the child if it still runs."""
        ...


class GroupGuard:
    """For macOS and Linux. The child stays in this process's group, so that a signal to the group
    reaches it."""

    def __init__(self, child: subprocess.Popen[bytes]) -> None:
        self._child = child
        atexit.register(self.close)

    def close(self) -> None:
        atexit.unregister(self.close)
        if self._child.poll() is None:
            self._child.terminate()
            try:
                self._child.wait(_STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                self._child.kill()
                self._child.wait(_STOP_WAIT_S)


class JobGuard:
    """For Windows."""

    def __init__(self, child: subprocess.Popen[bytes]) -> None:
        self._child = child
        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.OpenProcess.restype = ctypes.c_void_p
        self._kernel32 = kernel32
        self._job = ctypes.c_void_p(kernel32.CreateJobObjectW(None, None))
        limits = _ExtendedLimits()
        limits.LimitFlags = _KILL_ON_JOB_CLOSE
        process = ctypes.c_void_p(kernel32.OpenProcess(_TERMINATE_AND_SET_QUOTA, False, child.pid))
        held = kernel32.SetInformationJobObject(
            self._job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ) and kernel32.AssignProcessToJobObject(self._job, process)
        error = ctypes.get_last_error()  # pyright: ignore
        kernel32.CloseHandle(process)
        if not held and child.poll() is None:
            child.kill()
            self.close()
            raise OSError(error, "cannot tie llama-server to this process")

    def close(self) -> None:
        if self._job:
            self._kernel32.CloseHandle(self._job)
            self._job = None
            self._child.wait(_STOP_WAIT_S)


def guard(child: subprocess.Popen[bytes], platform: str = sys.platform) -> Guard:
    return JobGuard(child) if platform == "win32" else GroupGuard(child)


class _ExtendedLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION with its nested structures laid flat."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
        ("IoCounters", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]
