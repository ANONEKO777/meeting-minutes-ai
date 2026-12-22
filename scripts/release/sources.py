"""Collect the source that has to be offered with the app, in one zip for the release page.

    python scripts/release/sources.py --appdir <unpacked AppImage> --out <file.zip>

These parts of the app are under the LGPL or the GPL, whose terms ask for the source of the very
version a person got:

    ffmpeg/        the FFmpeg inside every app, with the script and the pins that build it
    lxml/          lxml and the GNU libiconv that is linked into its wheels
    gcc-runtime/   the two GCC libraries that NumPy brings into the Linux app
    ubuntu/        the Ubuntu packages whose libraries are inside the Linux app

Run it on the computer that packed the AppImage, before anything else is installed there: dpkg tells
which package a library came from. A library whose source is not found is an error, so a release
never goes out without it. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from build_tools import PINS as TOOL_PINS
from build_tools import BuildError, checkout, load_pins

ROOT = Path(__file__).resolve().parents[2]
PINS = ROOT / "installer" / "source-pins.json"
LAUNCHPAD = "https://launchpad.net/ubuntu/+archive/primary/+sourcefiles"
LIBRARY_FOLDERS = (
    "/usr/lib/x86_64-linux-gnu",
    "/lib/x86_64-linux-gnu",
    "/usr/lib/x86_64-linux-gnu/pulseaudio",
    "/usr/lib",
)
_GCC_RUNTIME = re.compile(r"(libgfortran|libquadmath)\b.*\.so")
_PERMISSIVE = re.compile(r"libscipy_openblas.*|libgsttauriasset\.so")
"""Libraries that are in no Ubuntu package and ask for no source: OpenBLAS (BSD) from NumPy, and the
audio plugin of Tauri (MIT or Apache-2.0)."""


class SourceError(Exception):
    pass


def digest(path: Path) -> str:
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def fetch(bases: Sequence[str], name: str, sha256: str | None, folder: Path) -> Path:
    """`name` from the first address that gives the pinned file."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    failures: list[str] = []
    for wait in (0, 10, 30):
        time.sleep(wait)
        for base in bases:
            request = urllib.request.Request(f"{base}/{name}", headers={"User-Agent": "sources"})
            try:
                with (
                    urllib.request.urlopen(request, timeout=120) as reply,
                    target.open("wb") as out,
                ):
                    shutil.copyfileobj(reply, out)
            except OSError as error:
                failures.append(f"{base}: {error}")
                continue
            if sha256 is None or digest(target) == sha256:
                return target
            failures.append(f"{base}: another file, SHA-256 {digest(target)}")
    target.unlink(missing_ok=True)
    raise SourceError(f"cannot get {name}: " + "; ".join(failures))


# ---- what every app carries ----------------------------------------------------------------------


def collect_ffmpeg(out: Path, work: Path) -> None:
    source = load_pins().ffmpeg
    tree = checkout(source, work / "ffmpeg")
    out.mkdir(parents=True)
    name = f"ffmpeg-{source.commit}"
    subprocess.run(
        ["git", "-C", tree, "archive", f"--prefix={name}/", "-o", out / f"{name}.tar.gz", "HEAD"],
        check=True,
    )
    for file in (TOOL_PINS, ROOT / "scripts" / "release" / "build_tools.py"):
        shutil.copy(file, out)


def locked_source(package: str) -> tuple[str, str, str]:
    """The version, address and SHA-256 of a package's source in uv.lock."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [found] = [held for held in lock["package"] if held["name"] == package]
    return found["version"], found["sdist"]["url"], found["sdist"]["hash"].removeprefix("sha256:")


def collect_lxml(pins: Mapping[str, Any], out: Path) -> None:
    version, url, sha256 = locked_source("lxml")
    if version != pins["version"]:
        raise SourceError(
            f"uv.lock has lxml {version}, and {PINS.name} knows the libiconv of {pins['version']}. "
            "Read which one the new wheels link, in the file the comment there names"
        )
    base, _, name = url.rpartition("/")
    fetch([base], name, sha256, out)
    for part in pins["libiconv"]:
        fetch([pins["from"]], part["name"], part["sha256"], out)


# ---- what the Linux app carries ------------------------------------------------------------------


def libraries_in(folder: Path) -> list[Path]:
    def is_elf(path: Path) -> bool:
        with path.open("rb") as data:
            return data.read(4) == b"\x7fELF"

    return [
        path
        for path in sorted(folder.rglob("*"))
        if path.is_file() and not path.is_symlink() and is_elf(path)
    ]


def build_id(readelf_n: str) -> str | None:
    found = re.search(r"Build ID: ([0-9a-f]+)", readelf_n)
    return found and found[1]


def collect_gcc_runtime(pins: Mapping[str, Any], libraries: Iterable[Path], out: Path) -> None:
    for library in libraries:
        matched = _GCC_RUNTIME.match(library.name)
        assert matched is not None
        pin = pins["libraries"][matched[1]]
        notes = subprocess.run(
            ["readelf", "-n", library], check=True, capture_output=True, text=True
        ).stdout
        if (found := build_id(notes)) != pin["build_id"]:
            raise SourceError(
                f"{library.name} has the build id {found}, {PINS.name} knows {pin['build_id']}. "
                "NumPy changed: find the source package of the new file"
            )
        if not (out / pin["name"]).is_file():
            fetch(pins["from"], pin["name"], pin["sha256"], out)


def package_of(name: str) -> tuple[str, str] | None:
    """The source package, and its version, of an installed library with this path below a library
    folder."""
    for folder in LIBRARY_FOLDERS:
        path = Path(folder) / name
        if not path.exists():
            continue
        for known in dict.fromkeys([str(path), str(path.resolve())]):
            owner = subprocess.run(["dpkg-query", "-S", known], capture_output=True, text=True)
            if owner.returncode == 0:
                package = owner.stdout.split(": ")[0].split(",")[0]
                source, version = subprocess.run(
                    ["dpkg-query", "-W", "-f=${source:Package} ${source:Version}", package],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.split()
                return source, version
    return None


def files_of(dsc: str) -> list[tuple[str, str]]:
    """The name and SHA-256 of each file a Debian source control file lists."""
    listed = re.search(r"^Checksums-Sha256:\n((?: .+\n)+)", dsc, re.MULTILINE)
    if listed is None:
        raise SourceError("a .dsc lists no SHA-256")
    rows = [line.split() for line in listed[1].splitlines()]
    return [(name, sha256) for sha256, _, name in rows]


def collect_ubuntu(packages: Iterable[tuple[str, str]], out: Path) -> None:
    def collect(package: tuple[str, str]) -> None:
        source, version = package
        # The page has the epoch in its address, and the files do not have it in their names.
        plain = version.partition(":")[2] or version
        base, folder = f"{LAUNCHPAD}/{source}/{version}", out / f"{source}_{plain}"
        dsc = fetch([base], f"{source}_{plain}.dsc", None, folder)
        for name, sha256 in files_of(dsc.read_text(encoding="utf-8", errors="replace")):
            fetch([base], name, sha256, folder)
        print(f"ubuntu/{folder.name}", flush=True)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(collect, packages))


def collect_linux(pins: Mapping[str, Any], appdir: Path, out: Path) -> dict[str, list[str]]:
    """Every library in the AppImage by the source it needs. The .deb carries a part of these."""
    [backend] = appdir.glob("usr/lib/*/backend")
    # linuxdeploy puts a second copy of the libraries whisper.cpp needs beside the system's.
    whisper = {path.name for path in libraries_in(backend.parent / "runtimes")}
    owners: dict[tuple[str, str], list[str]] = {}
    gcc_runtime: list[Path] = []
    unknown: list[str] = []
    for library in libraries_in(appdir / "usr"):
        shown = library.relative_to(appdir).as_posix()
        ours = library.is_relative_to(backend.parent)
        if _GCC_RUNTIME.match(library.name):
            gcc_runtime.append(library)
        elif library.name in whisper or (ours and library.parent != backend / "_internal"):
            continue  # Built from installer/tools.json, or a part of a Python package.
        elif package := package_of(
            library.name if ours else shown.removeprefix("usr/").removeprefix("lib/")
        ):
            owners.setdefault(package, []).append(shown)
        elif ours:
            print(f"{shown} is in no Ubuntu package, so it came with Python or a Python package")
        elif not shown.startswith("usr/bin/") and not _PERMISSIVE.fullmatch(library.name):
            unknown.append(shown)
    if unknown:
        raise SourceError(f"no source is known for {unknown}")
    print(f"{len(owners)} Ubuntu source packages", flush=True)
    collect_gcc_runtime(pins, gcc_runtime, out / "gcc-runtime")
    collect_ubuntu(sorted(owners), out / "ubuntu")
    return {f"{source} {version}": sorted(held) for (source, version), held in owners.items()}


README = """Source code that belongs to a release of Meeting Minutes AI
https://github.com/ANONEKO777/meeting-minutes-ai

The app's own source is in that repository, at the tag of this release. This archive has the source
of the parts inside the app whose license (LGPL or GPL) asks for it.

ffmpeg/       In every app: FFmpeg, unchanged, with the script (build_tools.py) and the options
              (tools.json) that build the two programs in the app's ffmpeg folder.
lxml/         In every app: lxml and GNU libiconv, which is linked into it. Build lxml with a
              libiconv of your own to replace it.
gcc-runtime/  In the Linux app: the Red Hat packages that libgfortran and libquadmath in NumPy
              were built from.
ubuntu/       In the Linux app: the Ubuntu 22.04 source packages of the system libraries that the
              AppImage and the background service carry. libraries.json tells which is which.
"""


def pack(folder: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    # Stored, because nearly everything in it is compressed already.
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as packed:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                packed.write(path, path.relative_to(folder).as_posix())


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--appdir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    work = ROOT / "installer" / "build" / "sources"
    shutil.rmtree(work, ignore_errors=True)
    folder = work / "zip"
    folder.mkdir(parents=True)
    try:
        libraries = collect_linux(pins["gcc_runtime"], args.appdir.resolve(), folder)
        collect_ffmpeg(folder / "ffmpeg", work)
        collect_lxml(pins["lxml"], folder / "lxml")
        (folder / "libraries.json").write_text(json.dumps(libraries, indent=2), encoding="utf-8")
        (folder / "README.txt").write_text(README, encoding="utf-8")
        pack(folder, args.out)
    except (SourceError, BuildError, OSError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"{args.out.name}: {args.out.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
