"""What this computer has to run models on. The commands and paths are arguments, so a test on any
system can read the answers of another one."""

from __future__ import annotations

import csv
import ctypes
import io
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.manager.platforms import Platform, detect_platform

_MIB = 1 << 20
_SMI_QUERY = ("--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits")
_SMI_OLD_PLACE = Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe")
_SMI_ATTEMPTS = 2
_COMMAND_TIMEOUT_S = 5.0
_AMD_VENDOR = "0x1002"
_SYSCTL = "/usr/sbin/sysctl"
LINUX_CARDS = Path("/sys/class/drm")

log = logging.getLogger(__name__)

Run = Callable[[Sequence[str]], str | None]
"""Runs a command and gives what it printed, or None when it failed."""


@dataclass(frozen=True, slots=True)
class Gpu:
    name: str
    memory_mib: int | None
    """On a Mac, the memory the CPU and the GPU share."""
    driver: str | None


@dataclass(frozen=True, slots=True)
class Hardware:
    platform: Platform
    gpu: Gpu | None
    ram_mib: int | None
    probe_failed: bool = False
    """The driver's tool is here and gave no answer, so `gpu` is None without meaning there is
    no card."""


def run_command(command: Sequence[str]) -> str | None:
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_COMMAND_TIMEOUT_S,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = done.stdout.decode("utf-8", errors="replace")
    # nvidia-smi exits with an error on a computer whose driver is there and whose card is not.
    return text if done.returncode == 0 or "No devices were found" in text else None


def find_nvidia_smi(platform: Platform, env: Mapping[str, str]) -> Path | None:
    places: list[Path] = []
    if platform is Platform.WIN_X64:
        if root := env.get("SystemRoot"):
            places.append(Path(root) / "System32" / "nvidia-smi.exe")
        places.append(_SMI_OLD_PLACE)
    else:
        places += [
            Path(folder) / "nvidia-smi"
            for folder in env.get("PATH", "").split(os.pathsep)
            if Path(folder).is_absolute()
        ]
    return next((place for place in places if place.is_file()), None)


def _whole(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() else None


def parse_nvidia_smi(text: str) -> list[Gpu]:
    gpus: list[Gpu] = []
    for row in csv.reader(io.StringIO(text), skipinitialspace=True):
        if len(row) != 3:
            continue
        name, memory, driver = (cell.strip() for cell in row)
        known_driver = driver if re.fullmatch(r"\d+(\.\d+)+", driver) else None
        gpus.append(Gpu(name, _whole(memory), known_driver))
    return gpus


def read_amd_cards(cards: Path) -> list[Gpu]:
    """The cards the Linux amdgpu driver lists with their own memory."""
    gpus: list[Gpu] = []
    for vendor_file in sorted(cards.glob("card*/device/vendor")):
        try:
            if vendor_file.read_text("ascii").strip() != _AMD_VENDOR:
                continue
            total = vendor_file.with_name("mem_info_vram_total").read_text("ascii").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if (memory := _whole(total)) is not None:
            gpus.append(Gpu("AMD 顯示卡", memory // _MIB, None))
    return gpus


def _largest(gpus: list[Gpu]) -> Gpu | None:
    return max(gpus, key=lambda gpu: gpu.memory_mib or 0, default=None)


def _detect_mac(run: Run) -> Hardware:
    memory = _whole((run([_SYSCTL, "-n", "hw.memsize"]) or "").strip())
    ram_mib = None if memory is None else memory // _MIB
    chip = (run([_SYSCTL, "-n", "machdep.cpu.brand_string"]) or "").strip()
    return Hardware(Platform.MACOS_ARM64, Gpu(chip or "Apple 晶片", ram_mib, None), ram_mib)


def detect(
    platform: Platform | None = None,
    *,
    env: Mapping[str, str] = os.environ,
    run: Run = run_command,
    cards: Path = LINUX_CARDS,
    ram_mib: Callable[[], int | None] | None = None,
) -> Hardware:
    platform = platform or detect_platform()
    if platform is Platform.MACOS_ARM64:
        return _detect_mac(run)
    gpus: list[Gpu] = []
    failed = False
    if (smi := find_nvidia_smi(platform, env)) is not None:
        answers = (run([str(smi), *_SMI_QUERY]) for _ in range(_SMI_ATTEMPTS))
        answer = next((text for text in answers if text is not None), None)
        failed = answer is None
        gpus = parse_nvidia_smi(answer or "")
    if platform is Platform.LINUX_X64:
        gpus += read_amd_cards(cards)
    gpu = _largest(gpus)
    ram = (ram_mib or total_ram_mib)()
    return Hardware(platform, gpu, ram, probe_failed=failed and gpu is None)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_ulong),
        ("load", ctypes.c_ulong),
        ("total", ctypes.c_ulonglong),
        *[(name, ctypes.c_ulonglong) for name in ("a", "b", "c", "d", "e", "f")],
    ]


def total_ram_mib() -> int | None:
    if sys.platform == "win32":
        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.total) // _MIB
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // _MIB
    except (OSError, ValueError):
        return None


_this_machine: Hardware | None = None


def this_machine() -> Hardware:
    """`detect()` once for the life of the process. A probe that failed is not kept, because
    nvidia-smi can fail under load and answer the next time."""
    global _this_machine
    if _this_machine is None:
        found = detect()
        if found.probe_failed:
            log.warning("nvidia-smi gave no answer")
            return found
        _this_machine = found
    return _this_machine
