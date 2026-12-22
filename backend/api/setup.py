"""What this computer runs, what it still needs, and the download of that."""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from fastapi import APIRouter
from pydantic import BaseModel

from backend.core.errors import AppError
from backend.manager.download import Cancelled, Phase, Progress, install
from backend.manager.folders import Folders, fetched_bytes, find
from backend.manager.hardware import Hardware, this_machine
from backend.manager.profiles import Selection, select
from backend.manager.registry import Asset, Registry, load

_MIB = 1 << 20
_REPORT_EVERY_S = 1.0
"""A subscriber gets every event from the first one again, and a download can take an hour."""

log = logging.getLogger(__name__)


class JobEvents(Protocol):
    def publish(self, event: str, data: Mapping[str, object]) -> None:
        """`event` is `status`, `progress`, `done`, `failed` or `cancelled`."""
        ...


class Jobs(Protocol):
    def start(self, run: Callable[[JobEvents, threading.Event], None]) -> str:
        """Always call `run` once, on a thread of its own, and give the id of the job at once.
        `run` never raises. It publishes `done`, `failed` or `cancelled` last, and stops soon after
        the event it is given is set."""
        ...


class DownloadRequest(BaseModel):
    ids: list[str]


_PHASE_TEXT = {
    Phase.CHECKING: "正在檢查已下載的部分",
    Phase.DOWNLOADING: "正在下載",
    Phase.WAITING: "連線中斷，稍後自動重試",
    Phase.UNPACKING: "正在解壓縮",
}


class _Reporter:
    """Turns the progress of an install into job events, few enough to be replayed."""

    def __init__(self, events: JobEvents) -> None:
        self._events = events
        self._stage: tuple[str, Phase] | None = None
        self._last = 0.0

    def __call__(self, progress: Progress) -> None:
        stage = (progress.asset.id, progress.phase)
        now = time.monotonic()
        if stage == self._stage and now - self._last < _REPORT_EVERY_S:
            return
        if stage != self._stage:
            text = f"{_PHASE_TEXT[progress.phase]}：{progress.asset.name}"
            self._events.publish("status", {"step": progress.asset.id, "message": text})
        self._stage, self._last = stage, now
        self._events.publish(
            "progress",
            {
                "step": progress.asset.id,
                "fraction": progress.asset_fraction,
                "overall": progress.overall,
            },
        )


def _asset_json(asset: Asset, folders: Folders) -> dict[str, Any]:
    return {
        "id": asset.id,
        "name": asset.name,
        "purpose": asset.purpose,
        "size_bytes": asset.download_bytes,
        "installed_bytes": asset.installed_bytes,
        "fetched_bytes": fetched_bytes(asset, folders),
        "license": " AND ".join(part.name for part in asset.licenses),
        "license_url": asset.licenses[0].url,
        "licenses": [{"name": part.name, "url": part.url} for part in asset.licenses],
        "sources": [file.url for file in asset.files],
        "state": "missing" if find(asset, folders) is None else "installed",
    }


def _disk_free(folder: Path) -> int:
    while not folder.exists():
        folder = folder.parent
    return shutil.disk_usage(folder).free


def _setup_json(hardware: Hardware, selection: Selection, folders: Folders) -> dict[str, Any]:
    gpu = hardware.gpu
    memory = gpu.memory_mib if gpu else None
    return {
        "hardware": {
            "platform": hardware.platform,
            "gpu_name": gpu.name if gpu else None,
            "vram_bytes": None if memory is None else memory * _MIB,
            "driver": gpu.driver if gpu else None,
            "ram_bytes": (hardware.ram_mib or 0) * _MIB,
            "disk_free_bytes": _disk_free(folders.data),
        },
        "profile": {
            "id": selection.profile.id,
            "label": selection.profile.label,
            "reason": selection.reason,
            "warnings": list(selection.warnings),
            "roles": {role: stage.model.id for role, stage in selection.stages.items()},
        },
        "models": [_asset_json(asset, folders) for asset in selection.assets],
        "folder": str(folders.data),
    }


class _Downloads:
    """One download job at a time, because two would write to the same `.part` file."""

    def __init__(self, folders: Folders, jobs: Jobs) -> None:
        self._folders, self._jobs = folders, jobs
        self._busy = threading.Lock()

    def start(self, assets: list[Asset]) -> str:
        if not self._busy.acquire(blocking=False):
            raise AppError("download_running", "已經在下載了，請等它完成或先取消。", status=409)

        def run(events: JobEvents, cancel: threading.Event) -> None:
            last: tuple[str, dict[str, object]] = ("done", {})
            try:
                install(assets, self._folders, _Reporter(events), cancel)
            except Cancelled:
                last = ("cancelled", {})
            except AppError as exc:
                last = ("failed", {"code": exc.code, "message": exc.message})
            except Exception:
                log.exception("a download stopped")
                last = ("failed", {"code": "internal", "message": "下載時發生未預期的錯誤。"})
            finally:
                self._busy.release()
            events.publish(*last)

        try:
            return self._jobs.start(run)
        except BaseException:
            self._busy.release()
            raise


def router(
    folders: Folders,
    jobs: Jobs,
    *,
    registry: Registry | None = None,
    hardware: Callable[[], Hardware] = this_machine,
) -> APIRouter:
    table = registry or load()
    downloads = _Downloads(folders, jobs)
    routes = APIRouter(prefix="/api/setup", tags=["setup"])

    @routes.get("")
    def setup() -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        machine = hardware()
        return _setup_json(machine, select(machine, table), folders)

    @routes.post("/downloads")
    def download(body: DownloadRequest) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        known = {asset.id: asset for asset in table.on(hardware().platform).assets}
        unknown = [asset_id for asset_id in body.ids if asset_id not in known]
        if unknown or not body.ids:
            raise AppError("unknown_model", "找不到要下載的模型，請重新整理頁面。", status=404)
        return {"job_id": downloads.start([known[asset_id] for asset_id in body.ids])}

    return routes
