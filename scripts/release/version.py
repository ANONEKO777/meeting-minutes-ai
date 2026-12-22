"""The app's version, which npm, Cargo, Python and Tauri each keep a copy of.

    python scripts/release/version.py                 check that the copies agree, and print it
    python scripts/release/version.py --tag v0.2.0    and that this tag names it
    python scripts/release/version.py --set 0.2.0     write a new version into every copy

tauri.conf.json decides: the installers are named after it, and the updater compares it with
latest.json. Standard library only.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = re.compile(r"\d+\.\d+\.\d+")
SOURCE = "app/src-tauri/tauri.conf.json"

_NAME = r'name = "meeting-minutes-ai"\nversion = "'
COPIES = (
    (SOURCE, r'^  "version": "'),
    ("app/package.json", r'^  "version": "'),
    ("app/package-lock.json", r'^  "version": "'),
    ("app/package-lock.json", r'^    "": \{\n +"name": "[^"]+",\n +"version": "'),
    ("app/src-tauri/Cargo.toml", rf"^\[package\]\n{_NAME}"),
    ("app/src-tauri/Cargo.lock", rf"^{_NAME}"),
    ("pyproject.toml", rf"^\[project\]\n{_NAME}"),
    ("uv.lock", rf"^{_NAME}"),
)
"""Each file with what stands before its version."""


class VersionError(Exception):
    pass


def _pattern(before: str) -> re.Pattern[str]:
    return re.compile(f'({before})([^"]+)', re.MULTILINE)


def read(root: Path) -> list[tuple[str, str]]:
    """Each copy: the file and the version in it."""
    found: list[tuple[str, str]] = []
    for file, before in COPIES:
        matches = _pattern(before).findall((root / file).read_text(encoding="utf-8"))
        if len(matches) != 1:
            raise VersionError(f"{file}: the version is there {len(matches)} times, not once")
        found.append((file, matches[0][-1]))
    return found


def check(root: Path, tag: str | None = None) -> str:
    copies = read(root)
    version = copies[0][1]
    if not VERSION.fullmatch(version):
        raise VersionError(f"{SOURCE} says {version}, which is not of the form 1.2.3")
    if others := [f"{file} says {held}" for file, held in copies if held != version]:
        raise VersionError(f"{SOURCE} says {version}, but " + ", ".join(others))
    if tag is not None and tag != f"v{version}":
        raise VersionError(f"the tag is {tag}, but the files say {version}")
    return version


def write(root: Path, version: str) -> None:
    if not VERSION.fullmatch(version):
        raise VersionError(f"{version} is not of the form 1.2.3")
    read(root)
    for file, before in COPIES:
        text = (root / file).read_text(encoding="utf-8")
        text = _pattern(before).sub(lambda match: match[1] + version, text)
        (root / file).write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--tag")
    parser.add_argument("--set", dest="new", metavar="1.2.3")
    args = parser.parse_args()
    try:
        if args.new:
            write(ROOT, args.new)
        print(check(ROOT, args.tag))
    except VersionError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
