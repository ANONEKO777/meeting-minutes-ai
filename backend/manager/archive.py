"""Unpack a downloaded archive without letting any entry out of its folder."""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

from backend.core.errors import AppError

_CHUNK = 1 << 20
_SYMLINK_MODE = 0o120000
_KEPT_MODE_BITS = 0o755
_OWN_FILE = 0o600
_OWN_FOLDER = 0o700

BeforeEach = Callable[[], None]
"""Called before each entry. It raises to stop."""


def _unsafe(name: str) -> AppError:
    return AppError("archive_unsafe", f"下載的壓縮檔含有不安全的路徑，已停止解壓縮：{name!r}")


def _place(name: str, root: Path) -> Path:
    """Where the entry `name` goes. `root` itself for the archive's own folder, such as `./`."""
    parts = [part for part in re.split(r"[\\/]", name) if part not in ("", ".")]
    place = root.joinpath(*parts)
    if (
        name.startswith(("/", "\\"))
        or any(":" in part or "\0" in part or not part.strip(" .") for part in parts)
        or not place.resolve().is_relative_to(root)
    ):
        raise _unsafe(name)
    return place


def _check_link(entry: tarfile.TarInfo) -> None:
    """A symlink may name a path below its own folder. With no `..` in any link, a chain of them
    cannot climb out either."""
    link = entry.linkname
    if (
        not link
        or link.startswith("/")
        or any(mark in link for mark in ("\\", ":", "\0"))
        or ".." in link.split("/")
    ):
        raise _unsafe(f"{entry.name} -> {link}")


def _unpack_zip(archive_file: Path, root: Path, before_each: BeforeEach) -> None:
    with zipfile.ZipFile(archive_file) as archive:
        entries = [(entry, _place(entry.filename, root)) for entry in archive.infolist()]
        for entry, _ in entries:
            if (entry.external_attr >> 16) & 0o170000 == _SYMLINK_MODE:
                raise _unsafe(entry.filename)
        for entry, place in entries:
            before_each()
            if entry.is_dir():
                place.mkdir(parents=True, exist_ok=True)
                continue
            place.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, place.open("wb") as out:
                shutil.copyfileobj(source, out, _CHUNK)


def _unpack_tar(archive_file: Path, root: Path, before_each: BeforeEach) -> None:
    """Files keep their execute bits. Nobody but the owner gets write access, and no program gets
    set-user-id."""
    with tarfile.open(archive_file) as archive:
        entries = [(entry, _place(entry.name, root)) for entry in archive.getmembers()]
        for entry, place in entries:
            if entry.issym():
                _check_link(entry)
            elif entry.islnk():
                _place(entry.linkname, root)
            elif not (entry.isdir() or entry.isfile()):
                raise _unsafe(entry.name)
            if place == root and not entry.isdir():
                raise _unsafe(entry.name)
        for entry, place in entries:
            before_each()
            place.parent.mkdir(parents=True, exist_ok=True)
            mode = entry.mode & _KEPT_MODE_BITS
            if entry.isdir():
                place.mkdir(exist_ok=True)
                place.chmod(mode | _OWN_FOLDER)
            elif entry.issym():
                os.symlink(entry.linkname, place)
                if not Path(os.path.realpath(place)).is_relative_to(root):
                    raise _unsafe(f"{entry.name} -> {entry.linkname}")
            elif entry.islnk():
                shutil.copyfile(_place(entry.linkname, root), place)
                place.chmod(mode | _OWN_FILE)
            else:
                source = archive.extractfile(entry)
                assert source is not None
                with source, place.open("wb") as out:
                    shutil.copyfileobj(source, out, _CHUNK)
                place.chmod(mode | _OWN_FILE)


def unpack(archive_file: Path, into: Path, before_each: BeforeEach = lambda: None) -> None:
    """Every entry is checked before the first one is written."""
    root = into.resolve()
    try:
        if zipfile.is_zipfile(archive_file):
            _unpack_zip(archive_file, root, before_each)
        else:
            _unpack_tar(archive_file, root, before_each)
    except (zipfile.BadZipFile, tarfile.TarError, zlib.error, EOFError) as exc:
        raise AppError("archive_damaged", f"壓縮檔 {archive_file.name} 損壞，請重新下載。") from exc
