"""Build the installers of the system this runs on, from the lock files and the pinned tools.

    python scripts/release/build_app.py
    python scripts/release/build_app.py --older <folder>

First `build_tools.py` has to have filled `installer/build/tools/<system>/`. This packs the backend
with PyInstaller, collects the license texts, runs `tauri build` with `installer/<system>.conf.json`
over the app's own configuration, and puts the files under the names a release gives them in
`installer/build/release/`:

    Windows    the NSIS installer
    macOS      the disk image, and the archive an installed app updates itself from
    Linux      the AppImage and the .deb

Nothing here is signed for the updater. That happens where nothing is built (release_files.py).

`--older`, after a first run, makes what try_update.py needs: the same app as version 0.0.1, which
trusts a key that is made here and thrown away, and the latest.json that offers it the new one.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

import bundler_tools
import notices
from build_tools import (
    BUILD,
    BuildError,
    load_pins,
    macos_needs,
    output_of,
    programs_in,
    version_key,
)
from release_files import CONFIG, disk_image, updates
from version import ROOT, VersionError, check

BUNDLE = ROOT / "app" / "src-tauri" / "target" / "release" / "bundle"
OUT = BUILD / "release"
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
RUST_TARGETS = {
    "windows": "x86_64-pc-windows-msvc",
    "macos": "aarch64-apple-darwin",
    "linux": "x86_64-unknown-linux-gnu",
}
BUNDLES = {"windows": "nsis", "macos": "app", "linux": "appimage,deb"}
MSVC_RUNTIME = {"msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"}
"""onnxruntime needs these, and a new Windows does not have them."""


def run(*command: str | Path, cwd: Path = ROOT, env: Mapping[str, str] | None = None) -> str:
    """Shows what the program writes while it runs, and gives it back."""
    words = [str(part) for part in command]
    # npm and npx are scripts on Windows, which only their full name starts.
    words[0] = shutil.which(words[0]) or words[0]
    print("+ " + " ".join(words), flush=True)
    said: list[bytes] = []
    with subprocess.Popen(
        words,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            # As bytes: a Windows console cannot show every character that npm writes.
            sys.stdout.buffer.write(line)
            sys.stdout.flush()
            said.append(line)
    if process.returncode != 0:
        raise BuildError(f"{words[0]} ended with {process.returncode}")
    return b"".join(said).decode("utf-8", errors="replace")


def pack_backend(system: str) -> None:
    run(
        sys.executable, "-m", "PyInstaller", "installer/backend.spec", "--noconfirm",
        "--distpath", BUILD, "--workpath", BUILD / "work" / "backend",
    )  # fmt: skip
    packed = BUILD / "backend"
    if system == "windows":
        found = {path.name.lower() for path in (packed / "_internal").iterdir()}
        if missing := sorted(MSVC_RUNTIME - found):
            raise BuildError(f"the backend was packed without {missing}")
    else:
        expect_old_enough(system, packed)


def expect_old_enough(system: str, folder: Path) -> None:
    """No program in `folder` asks for a newer system than the app supports."""
    pins = load_pins()
    limit = pins.macos_minimum if system == "macos" else pins.glibc_maximum
    asked: dict[str, str] = {}
    for path in programs_in(folder):
        if system == "macos":
            asked[path.name] = macos_needs("", output_of("vtool", "-show-build", path), "").system
        elif versions := glibc_versions(output_of("objdump", "-T", path)):
            asked[path.name] = max(versions, key=version_key)
    newest = max(asked.values(), key=version_key)
    print(f"{len(asked)} programs and libraries in {folder.name}, the newest needs {newest}")
    if newer := {n: v for n, v in asked.items() if version_key(v) > version_key(limit)}:
        raise BuildError(f"these need a newer system than {limit}: {newer}")


def glibc_versions(objdump_t: str) -> list[str]:
    return re.findall(r"GLIBC_(\d+(?:\.\d+)+)", objdump_t)


def collect_licenses(system: str) -> None:
    licenses = BUILD / "licenses"
    shutil.rmtree(licenses, ignore_errors=True)
    notices.collect(RUST_TARGETS[system], licenses)
    shutil.copy(ROOT / "installer" / "python-libraries-licenses.txt", licenses)


def bundle(system: str, *more: str | Path) -> None:
    shutil.rmtree(BUNDLE, ignore_errors=True)
    tools = bundler_tools.seed(BUILD / "bundler") if system == "linux" else {}
    said = run(
        "npx", "tauri", "build", "--verbose", "--bundles", BUNDLES[system],
        "--config", ROOT / "installer" / f"{system}.conf.json", *more, "--", "--locked",
        cwd=ROOT / "app", env=tools,
    )  # fmt: skip
    if system == "linux":
        bundler_tools.expect_no_download(said)


def only(folder: Path, pattern: str) -> Path:
    found = list(folder.glob(pattern))
    if len(found) != 1:
        raise BuildError(f"expected one {pattern} in {folder}, found {found}")
    return found[0]


def gather(system: str, version: str) -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    names = updates(version)
    if system == "windows":
        shutil.copy(only(BUNDLE / "nsis", "*-setup.exe"), OUT / names["windows-x86_64"])
    elif system == "linux":
        shutil.copy(only(BUNDLE / "appimage", "*.AppImage"), OUT / names["linux-x86_64"])
        shutil.copy(only(BUNDLE / "deb", "*.deb"), OUT / names["linux-x86_64-deb"])
    else:
        app = only(BUNDLE / "macos", "*.app")
        run("codesign", "--verify", "--deep", "--strict", "--verbose=2", app)
        # tar would add ._ files otherwise, which break the signature of the unpacked app.
        run(
            "tar", "--no-xattrs", "-czf", OUT / names["darwin-aarch64"], "-C", app.parent, app.name,
            env={"COPYFILE_DISABLE": "1"},
        )  # fmt: skip
        run(
            "uv", "run", "--no-project", "--python", platform.python_version(),
            "--with-requirements", "installer/mac/disk-image.txt",
            "python", "scripts/mac/disk_image.py", app, OUT / disk_image(version),
        )  # fmt: skip
    for path in sorted(OUT.iterdir()):
        print(f"{path.name}: {path.stat().st_size:,} bytes")


OLDER = {"windows": "windows-x86_64", "linux": "linux-x86_64"}
"""The update that try_update.py can drive on each system. A Mac's web view takes no orders."""
UPDATE_PORT, DEBUGGING_PORT = 18099, 18098


def make_older(system: str, version: str, out: Path) -> None:
    name = OLDER[system]
    new = OUT / updates(version)[name]
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as folder:
        key, overlay = Path(folder) / "key", Path(folder) / "older.json"
        cli = ("node", ROOT / "app" / "node_modules" / "@tauri-apps" / "cli" / "tauri.js", "signer")
        run(*cli, "generate", "--write-keys", key, "--password", "throwaway", "--ci")
        updater = {
            "pubkey": key.with_suffix(".pub").read_text(encoding="utf-8").strip(),
            # The offer comes from this computer.
            "dangerousInsecureTransportProtocol": True,
        }
        # On a runner WebView2 passes over the variable that opens this port in other tests.
        windows = json.loads(CONFIG.read_text(encoding="utf-8"))["app"]["windows"]
        windows[0]["additionalBrowserArgs"] = f"--remote-debugging-port={DEBUGGING_PORT}"
        older = {
            "version": "0.0.1",
            "app": {"windows": windows},
            "plugins": {"updater": updater},
        }
        overlay.write_text(json.dumps(older), encoding="utf-8")
        bundle(system, "--config", overlay)
        run(*cli, "sign", "--private-key-path", key, "--password", "throwaway",
            "--app-version", version, new)  # fmt: skip
    signature = new.with_name(new.name + ".sig")
    offer = {
        "version": version,
        "notes": "試用更新",
        "platforms": {
            name: {
                "signature": signature.read_text(encoding="utf-8").strip(),
                "url": f"http://127.0.0.1:{UPDATE_PORT}/{new.name}",
            }
        },
    }
    signature.unlink()
    (out / "latest.json").write_text(json.dumps(offer), encoding="utf-8")
    made = only(BUNDLE / ("nsis" if system == "windows" else "appimage"), f"*{new.suffix}")
    shutil.copy(made, out / f"older{new.suffix}")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--older", type=Path)
    older: Path | None = parser.parse_args().older
    system = SYSTEMS[sys.platform]
    print(f"Python {platform.python_version()} with {ssl.OPENSSL_VERSION}")
    try:
        version = check(ROOT)
        if older is not None:
            make_older(system, version, older)
            return 0
        if not (BUILD / "tools" / system / "ffmpeg").is_dir():
            raise BuildError(f"no tools for {system}: run scripts/release/build_tools.py first")
        run("npm", "ci", cwd=ROOT / "app")
        collect_licenses(system)
        pack_backend(system)
        bundle(system)
        gather(system, version)
    except (BuildError, VersionError, notices.NoticeError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
