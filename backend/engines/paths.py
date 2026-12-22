"""How files are named to the speech programs, whose folders may be named in any script.

On Windows whisper-cli takes its model path in the wrong encoding, so a Chinese folder crashes it,
and CrispASR cannot open a non-ASCII model path. Both open a plain ASCII path below their working
folder, whatever that folder is called. Never one with a `..`. The program's own path may be in
any script. macOS and Linux programs are given every path as it is.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from backend.core.data_lock import try_lock
from backend.core.private_dir import make_private_dir

log = logging.getLogger(__name__)

_WORK_PREFIX = "mmai-asr-"
_IN_USE = "in-use.lock"
_UNMARKED_AGE_S = 86400.0


def work_base(temp: Path | None = None, system: str = sys.platform) -> Path:
    """The temp folder, or the root of its drive when a Windows user name puts the temp folder out
    of ASCII."""
    temp = temp or Path(tempfile.gettempdir())
    return Path(temp.anchor) if system == "win32" and not str(temp).isascii() else temp


@contextmanager
def work_folder() -> Generator[Path]:
    """A fresh folder that other accounts cannot open, because it holds pieces of the meeting. It
    is marked as in use until this ends, and then removed."""
    try:
        work = make_private_dir(_WORK_PREFIX, work_base())
    except OSError as exc:
        log.warning("cannot use %s for work files: %s", work_base(), exc)
        work = make_private_dir(_WORK_PREFIX, Path(tempfile.gettempdir()))
    try:
        with (work / _IN_USE).open("wb") as mark:
            try_lock(mark.fileno())
            yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _abandoned(folder: Path) -> bool:
    """Whether no running process works in `folder`. One of another account cannot be opened and
    counts as in use. A link or a junction is not a folder this made."""
    try:
        found = folder.lstat()
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if getattr(found, "st_file_attributes", 0) & reparse or not stat.S_ISDIR(found.st_mode):
            return False
        try:
            with (folder / _IN_USE).open("r+b") as mark:
                return try_lock(mark.fileno())
        except FileNotFoundError:
            # Perhaps made this very moment by another process: only age tells.
            return time.time() - found.st_mtime > _UNMARKED_AGE_S
    except OSError:
        return False


def clear_abandoned_work() -> None:
    """Remove the work folders of runs that were killed: they hold the sound of meetings."""
    for place in {work_base(), Path(tempfile.gettempdir())}:
        for folder in place.glob(f"{_WORK_PREFIX}*"):
            if _abandoned(folder):
                shutil.rmtree(folder, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class Launch:
    folder: Path | None
    """The working folder to start the program in, or None to leave it as it is."""
    names: tuple[str, ...]
    """How to write each file on the command line, in the order given."""


def launch(files: Sequence[Path], system: str = sys.platform) -> Launch | None:
    """How to give a speech program its model `files`. None when it cannot open one of them, which
    is one with a non-ASCII name of its own."""
    if system != "win32" or all(str(file).isascii() for file in files):
        return Launch(None, tuple(map(str, files)))
    parents = [str(file.absolute().parent) for file in files if not str(file).isascii()]
    try:
        folder = Path(os.path.commonpath(parents))
    except ValueError:
        return None
    names: list[str] = []
    for file in files:
        name = str(file.absolute())
        if not name.isascii():
            name = str(file.absolute().relative_to(folder))
        if not name.isascii():
            return None
        names.append(name)
    return Launch(folder, tuple(names))
