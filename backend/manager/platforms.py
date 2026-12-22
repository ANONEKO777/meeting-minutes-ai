from __future__ import annotations

import platform as machine_info
import sys
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

from backend.core.errors import AppError

APP_FOLDER = "meeting-minutes-ai"


class Platform(StrEnum):
    WIN_X64 = "win-x64"
    MACOS_ARM64 = "macos-arm64"
    LINUX_X64 = "linux-x64"


def detect_platform(system: str = sys.platform, machine: str | None = None) -> Platform:
    machine = (machine_info.machine() if machine is None else machine).lower()
    if system == "win32":
        return Platform.WIN_X64
    if system == "darwin" and machine == "arm64":
        return Platform.MACOS_ARM64
    if system.startswith("linux") and machine in ("x86_64", "amd64"):
        return Platform.LINUX_X64
    name = {"darwin": "macOS", "linux": "Linux"}.get(system, system)
    raise AppError(
        "unsupported_platform",
        f"不支援這台電腦（{name}，{machine or '未知處理器'}）。"
        "支援 Windows x64、Apple 晶片的 Mac，以及 x86_64 的 Linux。",
    )


def default_data_folder(platform: Platform, env: Mapping[str, str], home: Path) -> Path:
    match platform:
        case Platform.WIN_X64:
            local = env.get("LOCALAPPDATA")
            base = Path(local) if local else home / "AppData" / "Local"
        case Platform.MACOS_ARM64:
            base = home / "Library" / "Application Support"
        case Platform.LINUX_X64:
            base = home / ".local" / "share"
    return base / APP_FOLDER
