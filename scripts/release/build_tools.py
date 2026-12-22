"""Build the FFmpeg and whisper.cpp that go inside the app, from sources pinned in installer/.

    python scripts/release/build_tools.py windows     on Ubuntu, with gcc-mingw-w64-x86-64
    python scripts/release/build_tools.py linux       on Ubuntu 22.04
    python scripts/release/build_tools.py macos       on an Apple-silicon Mac

installer/tools.json has the pins. FFmpeg only turns audio and video files into WAV: two LGPL
programs, with no other library than the C runtime linked in.
Windows gets no whisper.cpp from here: the app downloads the official build after install.

The result is `installer/build/tools/<target>/`:

    ffmpeg/                 ffmpeg, ffprobe, LICENSES.txt, BUILD.txt
    runtimes/<runtime>/     whisper-cli, whisper-server, their libraries, LICENSES.txt, BUILD.txt

Every run ends by checking what is there, also when it was built before. A program that asks for a
newer system than docs/SPEC.md section 5 allows, or for a library that system lacks, is an error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PINS = ROOT / "installer" / "tools.json"
BUILD = ROOT / "installer" / "build"

MACOS_METAL = "whispercpp-b5454-macos-metal"
LINUX_VULKAN = "whispercpp-b5454-linux-vulkan"
LINUX_CPU = "whispercpp-b5454-linux-cpu"
VULKAN_LIBRARY = "libggml-vulkan.so"
FFMPEG_PROGRAMS = ("ffmpeg", "ffprobe")
WHISPER_PROGRAMS = ("whisper-cli", "whisper-server")

SYSTEM_LIBRARIES = {
    "windows": re.compile(
        r"(advapi32|bcrypt|gdi32|kernel32|msvcrt|ole32|oleaut32|psapi|shell32|user32|ws2_32)\.dll",
        re.IGNORECASE,
    ),
    "linux": re.compile(r"(libc|libm|libstdc\+\+|libgcc_s|ld-linux-x86-64)\.so\.\d+"),
    "macos": re.compile(r"(/usr/lib|/System/Library)/.+"),
}

# A macOS without a weakly imported symbol leaves it empty, and the program crashes when it uses it.
# Add a name only after reading that the code asks for the macOS version first.
WEAK_IMPORTS = {
    "_OBJC_CLASS_$_MTLResidencySetDescriptor",
    "__availability_version_check",
    "_dispatch_once_f",
}

# Code of others inside whisper.cpp's tree that ends up in the programs. Each file gives the
# copyright line and says MIT; the permission text is the one in whisper.cpp's LICENSE.
MIT_PARTS = (
    ("cpp-httplib", "examples/server/httplib.h", ("Copyright (c) 2025 Yuji Hirose",)),
    (
        "JSON for Modern C++",
        "examples/json.hpp",
        (
            "2013-2022 Niels Lohmann <https://nlohmann.me>",
            "2008-2009 Björn Hoehrmann <bjoern@hoehrmann.de>",
            "2009 Florian Loitsch <https://florian.loitsch.com/>",
            "2016-2021 Evan Nemerson <evan@nemerson.com>",
            "2018 The Abseil Authors",
        ),
    ),
    (
        "YaRN rope scaling, https://github.com/jquesnelle/yarn",
        "ggml/src/ggml-cpu/ops.cpp",
        ("Copyright (c) 2023 Jeffrey Quesnelle and Bowen Peng",),
    ),
    (
        "llamafile matrix multiplication",
        "ggml/src/ggml-cpu/llamafile/sgemm.cpp",
        ("Copyright 2024 Mozilla Foundation",),
    ),
)
# These files end with their own license text, which starts at the given words.
LICENSED_FILES = (
    ("miniaudio", "examples/miniaudio.h", "This software is available as a choice of"),
    ("stb_vorbis", "examples/stb_vorbis.c", "This software is available under 2 licenses"),
)
MINGW_NOTICE = Path("/usr/share/doc/mingw-w64-common/copyright")


class BuildError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Source:
    version: str
    license: str
    repository: str
    commit: str


@dataclass(frozen=True, slots=True)
class Pins:
    windows_minimum: str
    macos_minimum: str
    glibc_maximum: str
    ffmpeg: Source
    ffmpeg_parts: Mapping[str, Sequence[str]]
    whisper: Source
    vulkan_sdk: Mapping[str, str]
    test_model: Mapping[str, str]


def load_pins() -> Pins:
    raw: dict[str, Any] = json.loads(PINS.read_text(encoding="utf-8"))
    raw["ffmpeg"], raw["whisper"] = Source(**raw["ffmpeg"]), Source(**raw["whisper"])
    return Pins(**raw)


def run(
    *command: str | Path, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> None:
    print("+ " + " ".join(map(str, command)), flush=True)
    subprocess.run([str(part) for part in command], cwd=cwd, env=env, check=True)


def output_of(*command: str | Path) -> str:
    return subprocess.run(
        [str(part) for part in command], check=True, capture_output=True, text=True
    ).stdout


def download(url: str, sha256: str, target: Path) -> Path:
    """`url` in `target`, kept only when it has the pinned hash. A copy that has it is reused."""
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        # LunarG answers 403 to the name Python gives itself.
        request = urllib.request.Request(url, headers={"User-Agent": "tools-build"})
        for wait in (5, 20, None):
            try:
                with urllib.request.urlopen(request, timeout=120) as reply, part.open("wb") as out:
                    shutil.copyfileobj(reply, out)
                break
            except OSError as error:
                if wait is None:
                    raise BuildError(f"cannot download {url}: {error}") from error
                time.sleep(wait)
        part.replace(target)
    with target.open("rb") as data:
        actual = hashlib.file_digest(data, "sha256").hexdigest()
    if actual != sha256:
        target.unlink()
        raise BuildError(f"{url} has SHA-256 {actual}, the pin is {sha256}")
    return target


def checkout(source: Source, tree: Path) -> Path:
    """The pinned commit, in an empty folder. git checks that the files hash to that name."""
    shutil.rmtree(tree, ignore_errors=True)
    tree.mkdir(parents=True)
    run("git", "init", "--quiet", cwd=tree)
    run("git", "fetch", "--quiet", "--depth=1", source.repository, source.commit, cwd=tree)
    run("git", "checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=tree)
    head = output_of("git", "-C", tree, "rev-parse", "HEAD").strip()
    if head != source.commit:
        raise BuildError(f"{source.repository} gave {head}, the pin is {source.commit}")
    return tree


def clean_env(pins: Pins) -> dict[str, str]:
    """No flag and no library folder of the machine reaches a compile."""
    dropped = (
        "PKG_CONFIG_PATH",
        "CPATH",
        "C_INCLUDE_PATH",
        "CPLUS_INCLUDE_PATH",
        "LIBRARY_PATH",
        "CFLAGS",
        "CXXFLAGS",
        "CPPFLAGS",
        "LDFLAGS",
    )
    env = {name: value for name, value in os.environ.items() if name not in dropped}
    return env | {"MACOSX_DEPLOYMENT_TARGET": pins.macos_minimum}


def ffmpeg_flags(pins: Pins, target: str) -> list[str]:
    """`--disable-autodetect` keeps out every library, and there is no `--enable-gpl`."""
    minimum = f"-mmacosx-version-min={pins.macos_minimum}"
    system = {
        "windows": [
            "--arch=x86_64",
            "--target-os=mingw32",
            "--enable-cross-compile",
            "--cross-prefix=x86_64-w64-mingw32-",
            "--extra-ldflags=-static",
        ],
        "linux": [],
        "macos": ["--cc=clang", f"--extra-cflags={minimum}", f"--extra-ldflags={minimum}"],
    }
    return [
        *system[target],
        "--disable-everything",
        "--disable-autodetect",
        "--disable-network",
        "--disable-doc",
        "--disable-debug",
        "--disable-avdevice",
        "--disable-swscale",
        "--disable-ffplay",
        *(f"--enable-{kind}={','.join(names)}" for kind, names in pins.ffmpeg_parts.items()),
    ]


def build_ffmpeg(pins: Pins, target: str, work: Path, out: Path) -> None:
    tree = checkout(pins.ffmpeg, work / "ffmpeg")
    # A shallow checkout has no tag to read the version from.
    (tree / "VERSION").write_text(pins.ffmpeg.version + "\n", encoding="utf-8")
    flags = ffmpeg_flags(pins, target)
    names = [f"{name}.exe" if target == "windows" else name for name in FFMPEG_PROGRAMS]
    env = clean_env(pins)
    try:
        run("./configure", *flags, cwd=tree, env=env)
    except subprocess.CalledProcessError:
        log = tree / "ffbuild" / "config.log"
        print(log.read_text(errors="replace")[-6000:] if log.is_file() else "no config.log")
        raise
    run("make", f"-j{os.cpu_count()}", *names, cwd=tree, env=env)
    out.mkdir(parents=True)
    for name in names:
        shutil.copy2(tree / name, out / name)
    notices = [
        section(f"FFmpeg {pins.ffmpeg.version}, {pins.ffmpeg.license}", tree / file)
        for file in ("LICENSE.md", "COPYING.LGPLv2.1")
    ]
    if target == "windows":
        notices.append(section("The mingw-w64 runtime, linked into both programs", MINGW_NOTICE))
    write_records(out, pins.ffmpeg, notices, flags)


def whisper_flags(pins: Pins, target: str) -> list[str]:
    """Nothing is tied to the processor of the machine that builds (`GGML_NATIVE=OFF`)."""
    system = {
        "macos": [
            f"-DCMAKE_OSX_DEPLOYMENT_TARGET={pins.macos_minimum}",
            "-DCMAKE_OSX_ARCHITECTURES=arm64",
            "-DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew;/usr/local",
            "-DBUILD_SHARED_LIBS=OFF",
            "-DGGML_METAL=ON",
            "-DGGML_METAL_EMBED_LIBRARY=ON",
        ],
        "linux": [
            "-DBUILD_SHARED_LIBS=ON",
            "-DGGML_VULKAN=ON",
            "-DGGML_BACKEND_DL=ON",
            "-DGGML_CPU_ALL_VARIANTS=ON",
            "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
            "-DCMAKE_INSTALL_RPATH=$ORIGIN",
        ],
    }
    return [
        "-DCMAKE_BUILD_TYPE=Release",
        "-DGGML_NATIVE=OFF",
        "-DGGML_OPENMP=OFF",
        "-DWHISPER_BUILD_TESTS=OFF",
        *system[target],
    ]


def build_whisper(pins: Pins, target: str, work: Path, runtimes: Path) -> None:
    tree = checkout(pins.whisper, work / "whisper")
    flags = whisper_flags(pins, target)
    env = clean_env(pins)
    notices = whisper_notices(pins, tree)
    if target == "linux":
        sdk = vulkan_sdk(pins, work)
        env |= {"VULKAN_SDK": str(sdk), "PATH": f"{sdk / 'bin'}{os.pathsep}{env['PATH']}"}
        header = (sdk / "include" / "vulkan" / "vulkan.hpp").read_text(encoding="utf-8")
        khronos = re.search(r"Copyright 2015-\d+ The Khronos Group Inc\.", header)
        if khronos is None:
            raise BuildError("vulkan.hpp no longer names its authors as expected")
        notices.append(mit_section("Vulkan headers (Apache-2.0 or MIT)", khronos[0], tree))
    build = tree / "_build"
    run("cmake", "-S", tree, "-B", build, *flags, env=env)
    run(
        "cmake", "--build", build, "-j", str(os.cpu_count()), "--target", *WHISPER_PROGRAMS, env=env
    )

    made = build / "bin"
    # One file for each name a program asks for: libwhisper.so.1, and the backends ggml loads.
    libraries = [
        path
        for path in sorted(made.glob("lib*.so*"))
        if re.fullmatch(r"lib[\w+-]+\.so\.\d+", path.name)
        or (path.name.startswith("libggml-") and path.suffix == ".so" and not path.is_symlink())
    ]
    for runtime in (MACOS_METAL,) if target == "macos" else (LINUX_VULKAN, LINUX_CPU):
        out = runtimes / runtime
        out.mkdir(parents=True)
        for path in [*(made / name for name in WHISPER_PROGRAMS), *libraries]:
            if runtime != LINUX_CPU or path.name != VULKAN_LIBRARY:
                shutil.copy(path, out / path.name)
        write_records(out, pins.whisper, notices, flags)


def vulkan_sdk(pins: Pins, work: Path) -> Path:
    """The headers and the shader compiler, which Ubuntu 22.04 does not package. Not shipped."""
    url = pins.vulkan_sdk["url"]
    archive = download(url, pins.vulkan_sdk["sha256"], work / url.rsplit("/", 1)[-1])
    into = work / "vulkan-sdk"
    shutil.rmtree(into, ignore_errors=True)
    with tarfile.open(archive) as held:
        held.extractall(into, filter="tar")
    [top] = into.iterdir()
    return top / "x86_64"


def section(title: str, text: str | Path) -> str:
    body = text if isinstance(text, str) else text.read_text(encoding="utf-8", errors="replace")
    return f"{'=' * 78}\n{title}\n{'=' * 78}\n{body.strip()}\n"


def mit_section(title: str, copyright_lines: str, tree: Path) -> str:
    text = (tree / "LICENSE").read_text(encoding="utf-8")
    return section(title, f"{copyright_lines}\n\n{text[text.index('Permission is hereby') :]}")


def whisper_notices(pins: Pins, tree: Path) -> list[str]:
    notices = [section(f"whisper.cpp and ggml {pins.whisper.version}, MIT", tree / "LICENSE")]
    for name, file, authors in MIT_PARTS:
        text = (tree / file).read_text(encoding="utf-8")
        if missing := [line for line in authors if line not in text]:
            raise BuildError(f"{file} no longer says {missing}; read what it says now")
        notices.append(mit_section(f"{name}, MIT ({file})", "\n".join(authors), tree))
    for name, file, start in LICENSED_FILES:
        text = (tree / file).read_text(encoding="utf-8", errors="replace")
        notices.append(section(f"{name} ({file})", text[text.rindex(start) :].replace("*/", "")))
    return notices


def write_records(out: Path, source: Source, notices: Iterable[str], flags: Sequence[str]) -> None:
    (out / "LICENSES.txt").write_text("\n".join(notices), encoding="utf-8")
    options = "\n".join(f"  {flag}" for flag in flags)
    (out / "BUILD.txt").write_text(
        f"{source.repository} at {source.version}, commit {source.commit} ({source.license}).\n"
        "Built by scripts/release/build_tools.py of "
        "https://github.com/ANONEKO777/meeting-minutes-ai with these options:\n\n"
        f"{options}\n",
        encoding="utf-8",
    )


def programs_in(folder: Path) -> list[Path]:
    """Every program and library, by the first bytes of the file."""
    starts = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe")
    return [
        path
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.read_bytes()[:4].startswith(starts)
    ]


def strip(target: str, path: Path) -> None:
    if target == "macos":
        run("strip", "-x", path)
        # An Apple-silicon program must carry a signature, and strip breaks the one it had.
        run("codesign", "--force", "--sign", "-", path)
    else:
        run(
            "x86_64-w64-mingw32-strip" if target == "windows" else "strip", "--strip-unneeded", path
        )


@dataclass(frozen=True, slots=True)
class Needs:
    """What a program asks of the computer it runs on."""

    system: str
    libraries: Sequence[str]
    weak: Sequence[str] = ()


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def windows_needs(objdump_p: str) -> Needs:
    parts = [
        re.search(rf"^M{part}SubsystemVersion\s+(\d+)", objdump_p, re.MULTILINE)
        for part in ("ajor", "inor")
    ]
    if None in parts:
        raise BuildError("objdump -p gave no subsystem version")
    return Needs(
        ".".join(part[1] for part in parts if part),
        re.findall(r"DLL Name: (\S+)", objdump_p),
    )


def linux_needs(objdump_p: str, objdump_t: str) -> Needs:
    versions = re.findall(r"GLIBC_(\d+(?:\.\d+)+)", objdump_t)
    if not versions:
        raise BuildError("objdump -T named no glibc version")
    return Needs(max(versions, key=version_key), re.findall(r"NEEDED\s+(\S+)", objdump_p))


def macos_needs(otool_l: str, vtool: str, nm: str) -> Needs:
    minimum = re.search(r"^\s*minos (\S+)", vtool, re.MULTILINE)
    if minimum is None:
        raise BuildError("vtool gave no minimum macOS")
    return Needs(
        minimum[1],
        [line.split(" (")[0].strip() for line in otool_l.splitlines()[1:]],
        re.findall(r"\(undefined[^)]*\) weak external (\S+)", nm),
    )


def read_needs(target: str, path: Path) -> Needs:
    if target == "windows":
        return windows_needs(output_of("x86_64-w64-mingw32-objdump", "-p", path))
    if target == "linux":
        return linux_needs(output_of("objdump", "-p", path), output_of("objdump", "-T", path))
    return macos_needs(
        output_of("otool", "-L", path),
        output_of("vtool", "-show-build", path),
        output_of("nm", "-m", "-u", path),
    )


def problems_of(pins: Pins, target: str, path: Path, needs: Needs) -> list[str]:
    limit = {
        "windows": pins.windows_minimum,
        "linux": pins.glibc_maximum,
        "macos": pins.macos_minimum,
    }[target]
    beside = {file.name for file in path.parent.iterdir()}
    allowed = beside | ({"libvulkan.so.1"} if path.name == VULKAN_LIBRARY else set[str]())
    problems: list[str] = []
    if version_key(needs.system) > version_key(limit):
        problems.append(f"needs {needs.system}, the app supports {limit}")
    if foreign := [
        name
        for name in needs.libraries
        if name not in allowed and not SYSTEM_LIBRARIES[target].fullmatch(name)
    ]:
        problems.append(f"needs libraries the system may not have: {foreign}")
    if unasked := sorted(set(needs.weak) - WEAK_IMPORTS):
        problems.append(f"imports weakly, and may crash where they are missing: {unasked}")
    return [f"{path.parent.name}/{path.name} {problem}" for problem in problems]


def check(pins: Pins, target: str, out: Path) -> None:
    problems: list[str] = []
    for path in programs_in(out):
        needs = read_needs(target, path)
        problems += problems_of(pins, target, path, needs)
        print(
            f"{path.relative_to(out)}: {path.stat().st_size:,} bytes, needs {needs.system}, "
            f"{' '.join(needs.libraries)}"
        )
    if problems:
        raise BuildError("\n".join(problems))


def build(pins: Pins, target: str, out: Path) -> None:
    work = BUILD / "work" / target
    shutil.rmtree(out, ignore_errors=True)
    unfinished = out.with_name(out.name + ".unfinished")
    shutil.rmtree(unfinished, ignore_errors=True)
    build_ffmpeg(pins, target, work, unfinished / "ffmpeg")
    if target != "windows":
        build_whisper(pins, target, work, unfinished / "runtimes")
    for path in programs_in(unfinished):
        strip(target, path)
    unfinished.rename(out)


def main() -> int:
    hosts: Mapping[str, Callable[[], bool]] = {
        "windows": lambda: sys.platform == "linux",
        "linux": lambda: sys.platform == "linux",
        "macos": lambda: sys.platform == "darwin",
    }
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("target", choices=tuple(hosts))
    target: str = parser.parse_args().target
    if not hosts[target]():
        parser.error(f"the {target} programs cannot be built on {sys.platform}")
    out = BUILD / "tools" / target
    try:
        pins = load_pins()
        if not out.is_dir():
            build(pins, target, out)
        check(pins, target, out)
    except (BuildError, OSError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
