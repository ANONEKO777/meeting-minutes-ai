"""Fetch the files of assets, check them and put them in place.

A kill at any moment is safe. What is fetched so far stays in a `.part` file, and the next run
hashes it and goes on from its end. A file reaches its final name only after its hash matched, and
a program folder only after all of it was unpacked.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import logging
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from backend.core.errors import AppError
from backend.manager.archive import unpack
from backend.manager.folders import (
    Folders,
    downloads_of,
    fetched_bytes,
    find,
    home_of,
    part_of,
    size_of,
    space_needed,
)
from backend.manager.registry import Asset, File

_CHUNK = 1 << 20
_USER_AGENT = "model-downloader/1"
_STAGING_SUFFIX = ".unpacking"
_RETRIED_STATUS = frozenset({408, 425, 429})
# Access denied, sharing violation, lock violation, folder not empty.
_HELD_BY_A_READER = frozenset({5, 32, 33, 145})

log = logging.getLogger(__name__)


class Cancelled(Exception):
    """The person stopped the download. What is on disk stays for the next one."""


class Phase(StrEnum):
    CHECKING = "checking"
    """Hashing what an earlier run left."""
    DOWNLOADING = "downloading"
    WAITING = "waiting"
    """The connection failed and the next try is soon."""
    UNPACKING = "unpacking"


@dataclass(frozen=True, slots=True)
class Progress:
    asset: Asset
    phase: Phase
    asset_fraction: float
    overall: float


@dataclass(frozen=True, slots=True)
class Patience:
    tries: int = 10
    """Failed tries in a row that brought no data, before giving up."""
    first_wait_s: float = 1.0
    longest_wait_s: float = 30.0
    silence_s: float = 30.0
    """How long a connection may send nothing."""
    held_folder_s: float = 30.0
    """How long another program, such as a virus scanner, may read fresh files."""


class _Interrupted(Exception):
    pass


Tell = Callable[[Phase, int], None]
"""Takes the phase and how many bytes of the file are on disk."""


def _gigabytes(count: int) -> str:
    return f"{count / 1e9:.1f} GB"


def check_space(folder: Path, needed: int) -> None:
    while not folder.exists():
        folder = folder.parent
    free = shutil.disk_usage(folder).free
    if needed > free:
        raise AppError(
            "disk_full",
            f"磁碟空間不足。需要 {_gigabytes(needed)}，{folder} 只剩 {_gigabytes(free)}。",
            status=507,
        )


def _hash_part(part: Path, cancel: threading.Event) -> Any:
    digest = hashlib.sha256()
    with part.open("rb") as source:
        while block := source.read(_CHUNK):
            if cancel.is_set():
                raise Cancelled
            digest.update(block)
    return digest


def _open(url: str, start: int, patience: Patience) -> Any:
    headers = {"User-Agent": _USER_AGENT}
    if start:
        headers["Range"] = f"bytes={start}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        return urllib.request.urlopen(request, timeout=patience.silence_s)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in _RETRIED_STATUS or exc.code >= 500:
            raise _Interrupted(f"HTTP {exc.code}") from exc
        raise AppError(
            "download_refused", f"下載網站拒絕了要求（HTTP {exc.code}）：{url}", status=502
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise _Interrupted(str(exc)) from exc


def _continues_at(response: Any, start: int) -> bool:
    match = re.match(r"bytes (\d+)-", response.headers.get("Content-Range") or "")
    return response.status == 206 and match is not None and int(match[1]) == start


def _receive(
    file: File, part: Path, tell: Tell, cancel: threading.Event, patience: Patience
) -> str:
    """One connection. Gives the hash of the whole file, or raises `_Interrupted`."""
    start = size_of(part)
    if start > file.size_bytes:
        part.unlink()
        start = 0
    if start:
        tell(Phase.CHECKING, start)
    digest = _hash_part(part, cancel) if start else hashlib.sha256()
    if start == file.size_bytes:
        return digest.hexdigest()
    with _open(file.url, start, patience) as response:
        if start and not _continues_at(response, start):
            start, digest = 0, hashlib.sha256()
        length = response.headers.get("Content-Length")
        if length is not None and int(length) != file.size_bytes - start:
            raise AppError(
                "download_changed",
                f"{file.name} 的大小和預期不同，下載來源可能已經更換，所以沒有下載。",
                status=502,
            )
        received = start
        with part.open("ab" if start else "wb") as out:
            while received < file.size_bytes:
                if cancel.is_set():
                    raise Cancelled
                try:
                    block = response.read1(min(_CHUNK, file.size_bytes - received))
                except (OSError, http.client.HTTPException) as exc:
                    raise _Interrupted(str(exc)) from exc
                if not block:
                    raise _Interrupted("the connection closed early")
                out.write(block)
                digest.update(block)
                received += len(block)
                tell(Phase.DOWNLOADING, received)
            out.flush()
            os.fsync(out.fileno())
    return digest.hexdigest()


def fetch(file: File, to: Path, tell: Tell, cancel: threading.Event, patience: Patience) -> None:
    if size_of(to) == file.size_bytes:
        return
    to.parent.mkdir(parents=True, exist_ok=True)
    part = part_of(to)
    failures = 0
    while True:
        before = size_of(part)
        try:
            digest = _receive(file, part, tell, cancel, patience)
            break
        except _Interrupted as exc:
            failures = 1 if size_of(part) > before else failures + 1
            log.warning("%s: try %d failed: %s", file.name, failures, exc)
            if failures >= patience.tries:
                raise AppError(
                    "download_interrupted",
                    f"下載 {file.name} 時連線中斷。請檢查網路後再試一次，會從中斷的地方繼續。",
                    status=502,
                ) from exc
            tell(Phase.WAITING, size_of(part))
            wait = min(patience.first_wait_s * 2 ** (failures - 1), patience.longest_wait_s)
            if cancel.wait(wait):
                raise Cancelled from exc
    if digest != file.sha256:
        part.unlink()
        raise AppError(
            "download_damaged",
            f"{file.name} 的內容和預期不同，已刪除。請再下載一次。",
            status=502,
        )
    os.replace(part, to)


def _once_let_go(step: Callable[[], None], cancel: threading.Event, patience: Patience) -> None:
    """Run `step` on fresh program files, again while Windows refuses because a virus scanner is
    still reading them."""
    deadline = time.monotonic() + patience.held_folder_s
    while True:
        try:
            return step()
        except OSError as exc:
            held = getattr(exc, "winerror", None) in _HELD_BY_A_READER
            if not held or time.monotonic() >= deadline:
                raise
        if cancel.wait(0.25):
            raise Cancelled


def _put_in_place(
    asset: Asset, waiting: Path, home: Path, cancel: threading.Event, patience: Patience
) -> None:
    if not any(file.is_archive for file in asset.files):
        home.mkdir(parents=True, exist_ok=True)
        for file in asset.files:
            if (waiting / file.name).exists():
                os.replace(waiting / file.name, home / file.name)
        return

    def stop_if_cancelled() -> None:
        if cancel.is_set():
            raise Cancelled

    def clear(folder: Path) -> None:
        if folder.exists():
            shutil.rmtree(folder)

    def swap() -> None:
        clear(home)
        os.replace(staging, home)

    staging = home.with_name(home.name + _STAGING_SUFFIX)
    _once_let_go(lambda: clear(staging), cancel, patience)
    staging.mkdir(parents=True)
    try:
        for file in asset.files:
            if file.is_archive:
                unpack(waiting / file.name, staging, stop_if_cancelled)
            else:
                shutil.copyfile(waiting / file.name, staging / file.name)
        lacking = [path for path in asset.paths if not (staging / path).is_file()]
        if lacking:
            raise AppError("archive_incomplete", f"「{asset.name}」的壓縮檔缺少 {lacking[0]}。")
        _once_let_go(swap, cancel, patience)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _install_one(
    asset: Asset,
    folders: Folders,
    tell: Tell,
    cancel: threading.Event,
    patience: Patience,
) -> None:
    waiting, home = downloads_of(asset, folders), home_of(asset, folders.data)
    settled = 0
    for file in asset.files:
        in_place = not file.is_archive and size_of(home / file.name) == file.size_bytes

        def tell_asset(phase: Phase, count: int, before: int = settled) -> None:
            tell(phase, before + count)

        if not in_place:
            fetch(file, waiting / file.name, tell_asset, cancel, patience)
        settled += file.size_bytes
    tell(Phase.UNPACKING, settled)
    _put_in_place(asset, waiting, home, cancel, patience)
    shutil.rmtree(waiting, ignore_errors=True)


def _disk_error(exc: OSError) -> AppError:
    if exc.errno == errno.ENOSPC:
        return AppError("disk_full", "磁碟空間不足，下載已停止。已下載的部分會保留。", status=507)
    where = exc.filename or "資料夾"
    if isinstance(exc, PermissionError):
        return AppError("files_in_use", f"無法寫入 {where}。請關閉正在使用它的程式後再試一次。")
    return AppError("disk_failed", f"無法寫入 {where}：{exc.strerror or exc}")


def install(
    assets: Sequence[Asset],
    folders: Folders,
    report: Callable[[Progress], None],
    cancel: threading.Event,
    patience: Patience = Patience(),
) -> None:
    """Download what is missing of `assets`, one after the other. Raises `Cancelled` or
    `AppError`. Only one call at a time may write to a data folder."""
    todo = [asset for asset in assets if find(asset, folders) is None]
    unavailable = next((asset for asset in todo if not asset.files), None)
    if unavailable is not None:
        raise AppError(
            "not_downloadable",
            f"「{unavailable.name}」隨 App 一起安裝，不能另外下載。請重新安裝這個 App。",
        )
    try:
        check_space(folders.data, sum(space_needed(asset, folders) for asset in todo))
        total = sum(asset.download_bytes for asset in todo)
        on_disk = {asset.id: fetched_bytes(asset, folders) for asset in todo}
        for asset in todo:

            def tell(phase: Phase, count: int, asset: Asset = asset) -> None:
                on_disk[asset.id] = count
                overall = sum(on_disk.values()) / total
                report(Progress(asset, phase, count / asset.download_bytes, overall))

            _install_one(asset, folders, tell, cancel, patience)
    except OSError as exc:
        log.warning("install failed", exc_info=True)
        raise _disk_error(exc) from exc
