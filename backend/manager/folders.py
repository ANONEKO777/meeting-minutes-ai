"""Where assets are, and whether one is complete. The files are the only record of an install.

<data>/models/<asset id>/...       written only by moving a checked file into place
<data>/runtimes/<asset id>/...     written only by renaming a whole unpacked folder
<data>/downloads/<asset id>/...    what a download has so far
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from backend.manager.registry import Asset, File, Runtime

PART_SUFFIX = ".part"


@dataclass(frozen=True, slots=True)
class Folders:
    data: Path
    """The only folder this package writes to."""
    read_only: Path | None = None
    """Another data folder whose models and runtimes are used where they are, for development."""
    bundle: Path | None = None
    """The folder inside the installed app that holds `runtimes/<asset id>/`."""


def size_of(path: Path) -> int:
    """The size of a file, or 0 when there is none."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def home_of(asset: Asset, root: Path) -> Path:
    return root / ("runtimes" if isinstance(asset, Runtime) else "models") / asset.id


def downloads_of(asset: Asset, folders: Folders) -> Path:
    return folders.data / "downloads" / asset.id


def part_of(path: Path) -> Path:
    return path.with_name(path.name + PART_SUFFIX)


def _is_complete(asset: Asset, home: Path) -> bool:
    plain = (file for file in asset.files if not file.is_archive)
    return all((home / path).is_file() for path in asset.paths) and all(
        size_of(home / file.name) == file.size_bytes for file in plain
    )


def find(asset: Asset, folders: Folders) -> Path | None:
    """The folder that holds the whole asset, or None."""
    roots = [folders.data, folders.read_only]
    if isinstance(asset, Runtime):
        roots.append(folders.bundle)
    homes = (home_of(asset, root) for root in roots if root is not None)
    return next((home for home in homes if _is_complete(asset, home)), None)


def _fetched(asset: Asset, file: File, folders: Folders) -> int:
    waiting = downloads_of(asset, folders) / file.name
    sizes = [size_of(waiting), size_of(part_of(waiting))]
    if not file.is_archive:
        sizes.append(size_of(home_of(asset, folders.data) / file.name))
    return min(max(sizes), file.size_bytes)


def fetched_bytes(asset: Asset, folders: Folders) -> int:
    """How much of the download is on disk."""
    if find(asset, folders) is not None:
        return asset.download_bytes
    return sum(_fetched(asset, file, folders) for file in asset.files)


def space_needed(asset: Asset, folders: Folders) -> int:
    """The free space an install still takes, with an archive and its contents side by side."""
    if find(asset, folders) is not None:
        return 0
    unpacked = sum(file.unpacked_bytes or 0 for file in asset.files)
    return asset.download_bytes - fetched_bytes(asset, folders) + unpacked
