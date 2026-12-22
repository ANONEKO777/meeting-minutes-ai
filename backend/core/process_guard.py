"""Tie a child program to this process, so a stopped backend leaves no engine running behind.

Windows kills every process of a job object when its handle closes, however this process dies.
macOS and Linux have no such thing, so there the children are remembered and stopped when this
process exits or gets SIGTERM or SIGHUP. A SIGKILL cannot be caught: after one the children are
only reached by a signal to the process group, which the desktop shell sends, because the backend
and its children share one group.
"""

from __future__ import annotations

import atexit
import ctypes
import logging
import os
import signal
import subprocess
import sys
import threading
from types import FrameType
from typing import Protocol

log = logging.getLogger(__name__)

Child = subprocess.Popen[bytes]

_JOB_EXTENDED_LIMIT_INFORMATION = 9
_JOB_KILL_ON_CLOSE = 0x2000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_TERM_GRACE_S = 3.0
_STOP_SIGNALS = ("SIGTERM", "SIGHUP")


class Guard(Protocol):
    def adopt(self, child: Child) -> None: ...

    def close(self) -> None: ...


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    )


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("Basic", _BasicLimits),
        ("Io", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class JobObject:
    """Windows closes the handle when this Python process dies for any reason."""

    def __init__(self) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        self._kernel32 = kernel32
        self._handle: int | None = kernel32.CreateJobObjectW(None, None)
        limits = _ExtendedLimits()
        limits.Basic.LimitFlags = _JOB_KILL_ON_CLOSE
        if not self._handle or not kernel32.SetInformationJobObject(
            self._handle,
            _JOB_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            log.warning("no job object: a hard kill would leave the engines running")
            self.close()

    def adopt(self, child: Child) -> None:
        if not self._handle:
            return
        rights = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE
        process = self._kernel32.OpenProcess(rights, False, child.pid)
        if not process:
            log.warning("cannot open pid %d to add it to the job object", child.pid)
            return
        try:
            if not self._kernel32.AssignProcessToJobObject(self._handle, process):
                log.warning("cannot add pid %d to the job object", child.pid)
        finally:
            self._kernel32.CloseHandle(process)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
        self._handle = None


class RememberedChildren:
    """For macOS and Linux. Holds on Windows too, except for the hard kill it cannot see."""

    def __init__(self) -> None:
        self._children: list[Child] = []
        self._lock = threading.Lock()

    def adopt(self, child: Child) -> None:
        with self._lock:
            self._children = [c for c in self._children if c.poll() is None]
            self._children.append(child)

    def close(self) -> None:
        """Ask each live child to end, wait a few seconds for all of them together, then kill the
        ones still running. Not held under the lock: a signal handler calls this too."""
        live = [c for c in self._children if c.poll() is None]
        for child in live:
            child.terminate()
        grace_s = _TERM_GRACE_S
        for child in live:
            try:
                child.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                grace_s = 0.0
        for child in live:
            if child.poll() is None:
                child.kill()


def make_guard(system: str = sys.platform) -> Guard:
    return JobObject() if system == "win32" else RememberedChildren()


_guard: Guard | None = None
_guard_lock = threading.Lock()


def adopt(child: Child) -> None:
    """Every engine and ffmpeg share one guard, which lives as long as this process."""
    global _guard
    with _guard_lock:
        if _guard is None:
            _guard = make_guard()
            atexit.register(_guard.close)
        _guard.adopt(child)


def _on_stop_signal(signum: int, frame: FrameType | None) -> None:
    if _guard is not None:
        _guard.close()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def stop_children_on_signals(system: str = sys.platform) -> None:
    """Call once from the main thread at start: Python allows no other thread to set a handler,
    and the first child is started from a worker thread. A signal that already has a handler is
    left alone, because a server that ends normally runs the exit hook."""
    if system == "win32":
        return
    for name in _STOP_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) is signal.SIG_DFL:
            signal.signal(number, _on_stop_signal)
