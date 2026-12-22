"""The files of a release: their names, the signatures of the updates, and the checks before upload.

    python scripts/release/release_files.py sign <folder> --notes <text>
    python scripts/release/release_files.py check <folder> [--public-key <file>]
    python scripts/release/release_files.py page --notes <text>
    python scripts/release/release_files.py public-key
    python scripts/release/release_files.py name-of-sources

The folder holds what build_app.py and sources.py made on the three systems, all six files. `sign`
signs the four that the updater of an installed app downloads, and writes latest.json, which tells
the apps about them, and SHA256SUMS.txt. The key is the text in TAURI_SIGNING_PRIVATE_KEY and its
password is in TAURI_SIGNING_PRIVATE_KEY_PASSWORD. Neither is ever printed. It needs the Tauri CLI
in app/node_modules (`npm --prefix app ci --ignore-scripts`).

`check` refuses a folder that lacks a file or has another one, and an update that an installed app
would refuse. Those trust the public key in tauri.conf.json, which `public-key` prints. `page`
prints the text of the release page. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from string import Template

from minisign import SignatureError, verify
from version import ROOT, VersionError
from version import check as version_of

CONFIG = ROOT / "app" / "src-tauri" / "tauri.conf.json"
PAGE = ROOT / "installer" / "release-page.md"
KEY = "TAURI_SIGNING_PRIVATE_KEY"
PASSWORD = "TAURI_SIGNING_PRIVATE_KEY_PASSWORD"
LATEST, SUMS = "latest.json", "SHA256SUMS.txt"
LARGEST = 2 * 1024**3
"""GitHub takes no release file of this size or more."""


class ReleaseError(Exception):
    pass


def product() -> str:
    """The app's name in file names. GitHub changes a space into a dot."""
    return json.loads(CONFIG.read_text(encoding="utf-8"))["productName"].replace(" ", "-")


def updates(version: str) -> dict[str, str]:
    """What the updater of each system downloads, by the name it looks for in latest.json."""
    stem = f"{product()}_{version}"
    return {
        "windows-x86_64": f"{stem}_x64-setup.exe",
        "darwin-aarch64": f"{stem}_aarch64.app.tar.gz",
        "linux-x86_64": f"{stem}_amd64.AppImage",
        "linux-x86_64-deb": f"{stem}_amd64.deb",
    }


def disk_image(version: str) -> str:
    return f"{product()}_{version}_aarch64.dmg"


def source_archive(version: str) -> str:
    return f"{product()}_{version}_sources.zip"


def built(version: str) -> set[str]:
    return {*updates(version).values(), disk_image(version), source_archive(version)}


def digest(path: Path) -> str:
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def expect_files(folder: Path, wanted: set[str]) -> None:
    found = {path.name for path in folder.iterdir()}
    if missing := sorted(wanted - found):
        raise ReleaseError(f"missing: {missing}")
    if extra := sorted(found - wanted):
        raise ReleaseError(f"not a part of a release: {extra}")
    if large := sorted(name for name in found if (folder / name).stat().st_size >= LARGEST):
        raise ReleaseError(f"GitHub takes no file of 2 GiB or more: {large}")


def sums(folder: Path) -> str:
    names = sorted(path.name for path in folder.iterdir() if path.name != SUMS)
    return "".join(f"{digest(folder / name)}  {name}\n" for name in names)


def latest(folder: Path, version: str, download: str, notes: str) -> dict[str, object]:
    return {
        "version": version,
        "notes": notes,
        "pub_date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": {
            system: {
                "signature": (folder / f"{name}.sig").read_text(encoding="utf-8").strip(),
                "url": f"{download}/{name}",
            }
            for system, name in updates(version).items()
        },
    }


def download_address(version: str) -> str:
    """Where a release of this version keeps its files, from the address that the app asks."""
    [endpoint] = json.loads(CONFIG.read_text(encoding="utf-8"))["plugins"]["updater"]["endpoints"]
    page, found, rest = endpoint.partition("/releases/latest/download/")
    if not found or rest != LATEST:
        raise ReleaseError(f"the app asks {endpoint}, where no GitHub release puts {LATEST}")
    return f"{page}/releases/download/v{version}"


def sign(folder: Path, version: str, notes: str, env: Mapping[str, str]) -> None:
    expect_files(folder, built(version))
    # What was pasted into a GitHub secret often ends in a line break.
    secrets = {name: env.get(name, "").strip() for name in (KEY, PASSWORD)}
    if empty := [name for name, value in secrets.items() if not value]:
        raise ReleaseError(
            f"no {' and no '.join(empty)}. docs/RELEASE.zh-TW.md tells how to add it"
        )
    cli = ROOT / "app" / "node_modules" / "@tauri-apps" / "cli" / "tauri.js"
    for name in updates(version).values():
        subprocess.run(
            ["node", cli, "signer", "sign", "--app-version", version, folder / name],
            env={**env, **secrets},
            stdin=subprocess.DEVNULL,
            check=True,
        )
    told = latest(folder, version, download_address(version), notes)
    (folder / LATEST).write_text(
        json.dumps(told, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )
    (folder / SUMS).write_text(sums(folder), encoding="utf-8", newline="\n")


def check(folder: Path, version: str, public_key: str) -> None:
    changing = updates(version)
    expect_files(
        folder, built(version) | {f"{name}.sig" for name in changing.values()} | {LATEST, SUMS}
    )
    if sums(folder) != (folder / SUMS).read_text(encoding="utf-8"):
        raise ReleaseError(f"{SUMS} does not fit the files")
    told = json.loads((folder / LATEST).read_text(encoding="utf-8"))
    wanted = latest(folder, version, download_address(version), told["notes"])
    if told != wanted | {"pub_date": told["pub_date"]}:
        raise ReleaseError(f"{LATEST} does not fit the files")
    for name in changing.values():
        signature = (folder / f"{name}.sig").read_text(encoding="utf-8").strip()
        try:
            verify((folder / name).read_bytes(), signature, public_key, version)
        except SignatureError as error:
            raise ReleaseError(f"an installed app would refuse {name}: {error}") from error


def trusted_key() -> str:
    key: str = json.loads(CONFIG.read_text(encoding="utf-8"))["plugins"]["updater"]["pubkey"]
    if not key:
        raise ReleaseError("tauri.conf.json has no public key yet. See docs/RELEASE.zh-TW.md")
    return key


def page(version: str, notes: str) -> str:
    names = updates(version)
    return Template(PAGE.read_text(encoding="utf-8")).substitute(
        notes=notes.strip(),
        windows=names["windows-x86_64"],
        macos=disk_image(version),
        appimage=names["linux-x86_64"],
        deb=names["linux-x86_64-deb"],
        sources=source_archive(version),
        sums=SUMS,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="what", required=True)
    for name in ("sign", "check", "page"):
        command = commands.add_parser(name)
        if name != "page":
            command.add_argument("folder", type=Path)
        if name == "check":
            command.add_argument("--public-key", type=Path)
        else:
            command.add_argument("--notes", required=True)
    commands.add_parser("public-key")
    commands.add_parser("name-of-sources")
    args = parser.parse_args()
    try:
        version = version_of(ROOT)
        if args.what == "sign":
            sign(args.folder, version, args.notes, os.environ)
        elif args.what == "check":
            given: Path | None = args.public_key
            key = trusted_key() if given is None else given.read_text(encoding="utf-8").strip()
            check(args.folder, version, key)
        else:
            print(
                page(version, args.notes) if args.what == "page"
                else trusted_key() if args.what == "public-key"
                else source_archive(version)
            )  # fmt: skip
            return 0
    except (ReleaseError, VersionError, OSError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"ok {args.what} {version}: " + ", ".join(sorted(p.name for p in args.folder.iterdir())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
