"""What build_tools.py reads from the platform tools, and what it refuses to ship."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release.build_tools import (
    VULKAN_LIBRARY,
    Needs,
    ffmpeg_flags,
    linux_needs,
    load_pins,
    macos_needs,
    problems_of,
    windows_needs,
)

PINS = load_pins()

WINDOWS_OBJDUMP = """
MajorSubsystemVersion	5
MinorSubsystemVersion	2
	DLL Name: KERNEL32.dll
	vma:  Hint/Ord Member-Name Bound-To
	DLL Name: libwinpthread-1.dll
"""
LINUX_OBJDUMP_P = "  NEEDED               libm.so.6\n  NEEDED               libc.so.6\n"
LINUX_OBJDUMP_T = """
0000 DF *UND* 0000 (GLIBC_2.9) pipe2
0000 DF *UND* 0000 (GLIBC_2.34) __libc_start_main
0000 DF *UND* 0000 (GLIBC_2.2.5) free
"""
OTOOL = "ffmpeg:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current 1351.0.0)\n"
VTOOL = "ffmpeg:\nLoad command 10\n      cmd LC_BUILD_VERSION\n    minos 14.0\n      sdk 15.5\n"
NM = """
                 (undefined) external _free (from libSystem)
                 (undefined) weak external _newer_call (from libSystem)
"""


def test_reads_what_each_system_tool_prints() -> None:
    assert windows_needs(WINDOWS_OBJDUMP) == Needs("5.2", ["KERNEL32.dll", "libwinpthread-1.dll"])
    assert linux_needs(LINUX_OBJDUMP_P, LINUX_OBJDUMP_T) == Needs(
        "2.34", ["libm.so.6", "libc.so.6"]
    )
    assert macos_needs(OTOOL, VTOOL, NM) == Needs(
        "14.0", ["/usr/lib/libSystem.B.dylib"], ["_newer_call"]
    )


@pytest.mark.parametrize(
    ("target", "needs"),
    [
        ("windows", Needs("10.0", ["KERNEL32.dll", "msvcrt.dll"])),
        ("linux", Needs("2.35", ["libc.so.6", "libstdc++.so.6"])),
        ("macos", Needs("14.0", ["/usr/lib/libc++.1.dylib"], ["_dispatch_once_f"])),
    ],
)
def test_accepts_a_program_the_oldest_supported_system_can_run(
    tmp_path: Path, target: str, needs: Needs
) -> None:
    assert problems_of(PINS, target, tmp_path / "ffmpeg", needs) == []


@pytest.mark.parametrize(
    ("target", "needs", "named"),
    [
        ("linux", Needs("2.38", []), "2.38"),
        ("macos", Needs("15.0", []), "15.0"),
        ("windows", Needs("5.2", ["libwinpthread-1.dll"]), "libwinpthread-1.dll"),
        ("macos", Needs("14.0", ["/opt/homebrew/lib/libx.dylib"]), "/opt/homebrew/lib/libx.dylib"),
        ("macos", Needs("14.0", [], ["_newer_call"]), "_newer_call"),
        ("linux", Needs("2.35", ["libvulkan.so.1"]), "libvulkan.so.1"),
    ],
)
def test_refuses_a_program_that_needs_more(
    tmp_path: Path, target: str, needs: Needs, named: str
) -> None:
    [problem] = problems_of(PINS, target, tmp_path / "whisper-cli", needs)
    assert named in problem


def test_only_the_vulkan_backend_may_need_vulkan(tmp_path: Path) -> None:
    needs = Needs("2.35", ["libvulkan.so.1"])
    assert problems_of(PINS, "linux", tmp_path / VULKAN_LIBRARY, needs) == []


def test_a_library_beside_the_program_counts_as_there(tmp_path: Path) -> None:
    (tmp_path / "libwhisper.so.1").touch()
    needs = Needs("2.35", ["libwhisper.so.1"])
    assert problems_of(PINS, "linux", tmp_path / "whisper-cli", needs) == []


@pytest.mark.parametrize("target", ["windows", "linux", "macos"])
def test_ffmpeg_is_asked_for_no_gpl_or_nonfree_part(target: str) -> None:
    flags = " ".join(ffmpeg_flags(PINS, target))
    assert "--disable-everything" in flags and "--disable-autodetect" in flags
    assert not any(word in flags for word in ("gpl", "nonfree", "version3", "enable-lib"))
