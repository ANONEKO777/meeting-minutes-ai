"""CPU time and memory for a meeting of two hours: `python scripts/m0/echo/cost.py <folder>`.

The folder gets the files, about 700 MB, and they are deleted at the end. Windows only."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

from cases import LENGTH_S, NAMES, make
from measure import pcm

from backend.core.audio import without_echo

HOURS = 2


class Counters(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("faults", wintypes.DWORD),
        *[(name, ctypes.c_size_t) for name in ("peak", "now", "a", "b", "c", "d", "e", "f")],
    ]


def memory_mb() -> tuple[float, float]:
    """The working set now and its peak."""
    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    handle = wintypes.HANDLE(-1)
    ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.size)
    return counters.now / 1e6, counters.peak / 1e6


def main() -> None:
    folder = Path(sys.argv[1])
    mic, system, wav = (folder / name for name in ("mic.pcm", "system.pcm", "mic.wav"))
    if len(sys.argv) == 2:
        case = make(NAMES[0], "speaker-5")
        for path, sound in ((mic, case.mic), (system, case.system)):
            path.write_bytes(pcm(sound).tobytes() * (HOURS * 3600 // LENGTH_S))
        print("run again with `go`, so that making the files does not count")
        return
    before, _ = memory_mb()
    cpu, wall = time.process_time(), time.perf_counter()
    without_echo(mic, system, wav)
    cpu, wall = time.process_time() - cpu, time.perf_counter() - wall
    _, peak = memory_mb()
    print(f"{HOURS} hours: {cpu:.0f} s of CPU, {wall:.0f} s, {before:.0f} MB before, {peak:.0f} MB")
    for path in (mic, system, wav):
        path.unlink()


if __name__ == "__main__":
    main()
