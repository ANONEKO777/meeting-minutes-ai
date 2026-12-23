"""Run one heavy program at a time on this computer, across every worktree.

    python scripts/model_slot.py --need-gb 3 -- <program> <arguments>

`--slot model` (the default) is for anything that loads a model, `--slot build` for release builds.
It waits until the slot is free and `--need-gb` of memory are left above the 8 GB that stay free,
and stops the program when free memory has been under 8 GB for 10 seconds. Whatever the program
started ends with it. Standard library only, Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import msvcrt
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import IO

KEEP_FREE_GB = 8.0
LOW_FOR_S = 10.0
LOCKS = Path(os.environ["LOCALAPPDATA"]) / "meeting-minutes-ai-dev"


class _Memory(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_ulong),
        ("load", ctypes.c_ulong),
        *[(name, ctypes.c_ulonglong) for name in ("total", "available", "a", "b", "c", "d", "e")],
    ]


def available_gb() -> float:
    state = _Memory()
    state.length = ctypes.sizeof(state)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise ctypes.WinError()
    return state.available / 2**30


class _JobLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", wintypes.DWORD),
        ("least_working_set", ctypes.c_size_t),
        ("most_working_set", ctypes.c_size_t),
        ("processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
        ("io", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


_EXTENDED_LIMITS = 9
_KILL_ON_CLOSE = 0x2000


def _end_together() -> None:
    """Put this process, and so all it starts, in a job that Windows ends when this process does.
    `taskkill /T` misses what Git Bash started, because that has another parent."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    # Never closed: that is what ends the others.
    job = kernel.CreateJobObjectW(None, None)
    limits = _JobLimits(flags=_KILL_ON_CLOSE)
    size = ctypes.sizeof(limits)
    if not (
        job
        and kernel.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(limits), size)
        and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def _take(lock: IO[bytes]) -> bool:
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _give_back(lock: IO[bytes]) -> None:
    lock.seek(0)
    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", choices=("model", "build"), default="model")
    parser.add_argument("--need-gb", type=float, default=2.0)
    parser.add_argument("--wait-s", type=float, default=3600.0)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    command = options.command[1:] if options.command[:1] == ["--"] else options.command
    if not command:
        parser.error("no program given")

    LOCKS.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + options.wait_s
    with open(LOCKS / f"{options.slot}.lock", "a+b") as lock:
        # Memory first: one that waits for memory must not keep the slot from a smaller one.
        while True:
            enough = available_gb() >= KEEP_FREE_GB + options.need_gb
            if enough and _take(lock):
                if available_gb() >= KEEP_FREE_GB + options.need_gb:
                    break
                _give_back(lock)
            if time.monotonic() > deadline:
                why = "the slot is taken" if enough else f"only {available_gb():.1f} GB free"
                print(f"model_slot: gave up, {why}", file=sys.stderr)
                return 75
            time.sleep(1)
        _end_together()
        child = subprocess.Popen(command)
        low_since: float | None = None
        lowest = available_gb()
        try:
            while child.poll() is None:
                free = available_gb()
                lowest = min(lowest, free)
                low_since = (low_since or time.monotonic()) if free < KEEP_FREE_GB else None
                if low_since is not None and time.monotonic() - low_since > LOW_FOR_S:
                    print(f"model_slot: stopped, {free:.1f} GB free", file=sys.stderr)
                    return 76
                time.sleep(0.2)
        finally:
            if child.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], check=False)
                child.wait()
        print(f"model_slot: exit {child.returncode}, lowest free {lowest:.1f} GB", file=sys.stderr)
        return child.returncode


if __name__ == "__main__":
    raise SystemExit(main())
