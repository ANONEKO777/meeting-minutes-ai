"""What this computer runs, what it still needs, and the download of that."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from fastapi import APIRouter
from pydantic import BaseModel

from backend.core.errors import AppError
from backend.core.ports import Cancelled
from backend.engines.settings import uses_terms
from backend.manager.download import Progress, install
from backend.manager.folders import Folders, fetched_bytes, find
from backend.manager.hardware import Hardware, this_machine
from backend.manager.profiles import Role, Selection, select
from backend.manager.registry import Asset, Registry, load

_MIB = 1 << 20


class DownloadJob(Protocol):
    """The part of a background job that a download uses."""

    @property
    def cancel(self) -> threading.Event: ...

    def progress(self, step: str, fraction: float, overall: float) -> None: ...


Work = Callable[[DownloadJob], Mapping[str, object]]
"""Gives what the `done` event says, or raises `Cancelled` or `AppError`."""


class StartedJob(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def finished(self) -> bool: ...


StartJob = Callable[[Work], StartedJob]
"""Runs the work in the background, publishes its events and gives the job at once. It needs no
turn at the model, so a download can go on during a meeting."""


class DownloadRequest(BaseModel):
    ids: list[str]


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
            "uses_terms": uses_terms(selection.stages[Role.RECOGNIZER].model.engine),
            "roles": {role: stage.model.id for role, stage in selection.stages.items()},
        },
        "models": [_asset_json(asset, folders) for asset in selection.assets],
        "folder": str(folders.data),
    }


def _download_work(folders: Folders, assets: list[Asset], turn: threading.Lock) -> Work:
    """`turn` is shared by all downloads, because two would write to the same `.part` file."""

    def work(job: DownloadJob) -> Mapping[str, object]:
        def report(progress: Progress) -> None:
            job.progress(progress.asset.id, progress.asset_fraction, progress.overall)

        while not turn.acquire(timeout=0.1):
            if job.cancel.is_set():
                raise Cancelled
        try:
            install(assets, folders, report, job.cancel)
        finally:
            turn.release()
        return {}

    return work


def router(
    folders: Folders,
    start: StartJob,
    *,
    registry: Registry | None = None,
    hardware: Callable[[], Hardware] = this_machine,
) -> APIRouter:
    table = registry or load()
    turn = threading.Lock()
    downloads: list[StartedJob] = []
    routes = APIRouter(prefix="/api/setup", tags=["setup"])

    @routes.get("")
    def setup() -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        machine = hardware()
        running = next((job.id for job in list(downloads) if not job.finished), None)
        return {
            **_setup_json(machine, select(machine, table), folders),
            "active_download": running,
        }

    @routes.post("/downloads")
    def download(body: DownloadRequest) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        known = {asset.id: asset for asset in table.on(hardware().platform).assets}
        unknown = [asset_id for asset_id in body.ids if asset_id not in known]
        if unknown or not body.ids:
            raise AppError("unknown_model", "找不到要下載的模型，請重新整理頁面。", status=404)
        wanted = [known[asset_id] for asset_id in body.ids]
        job = start(_download_work(folders, wanted, turn))
        downloads.append(job)
        return {"job_id": job.id}

    return routes
