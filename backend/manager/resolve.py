"""The one place that says which program and model do a job on this computer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from backend.core.errors import AppError
from backend.manager.folders import Folders, find
from backend.manager.hardware import Hardware, this_machine
from backend.manager.profiles import Role, select
from backend.manager.registry import Asset, Device, Registry, load

_shipped_registry = cache(load)


@dataclass(frozen=True, slots=True)
class Engine:
    role: Role
    engine: str | None
    """What the model is made for: `whispercpp`, `crispasr`, `llama.cpp` or a later one. None when
    the backend opens `model` itself. `program` is that program, except for captions, where
    CrispASR runs every model."""
    program: Path | None
    model: Path
    """The main file of the model."""
    files: Mapping[str, Path]
    """Every file of the model by its name in the registry, `model` included."""
    device: Device
    """CPU can come with a program that also runs on a GPU, so tell the program."""
    context_tokens: int | None
    """For the language model: the longest context this computer has the memory for."""
    identity: str
    """Changes when the model or the program does. For the fingerprint of a cached result."""


def _unavailable(role: Role) -> AppError:
    match role:
        case Role.LIVE:
            text = "這台電腦不能在會議中顯示即時字幕。錄音停止後仍會產生逐字稿。"
        case Role.DIARIZATION:
            text = "這個版本還沒有分辨說話者的模型。"
        case _:
            text = "這台電腦的設定不需要這個元件。"
    return AppError(f"{role}_unavailable", text, status=409)


def _missing(assets: list[Asset]) -> AppError:
    names = "、".join(f"「{asset.name}」" for asset in assets)
    if all(not asset.files for asset in assets):
        return AppError("app_incomplete", f"App 少了{names}，請重新安裝。", status=409)
    return AppError("engine_missing", f"還沒有安裝{names}，請先到設定下載。", status=409)


def resolve(
    role: Role,
    folders: Folders,
    *,
    hardware: Hardware | None = None,
    registry: Registry | None = None,
) -> Engine:
    """The installed program and model for `role`, or an `AppError` that names what is missing."""
    selection = select(hardware or this_machine(), registry or _shipped_registry())
    stage = selection.stages.get(role)
    if stage is None:
        raise _unavailable(role)
    model_home = find(stage.model, folders)
    runtime_home = find(stage.runtime, folders) if stage.runtime else None
    missing: list[Asset] = []
    if model_home is None:
        missing.append(stage.model)
    if stage.runtime is not None and runtime_home is None:
        missing.append(stage.runtime)
    if model_home is None or missing:
        raise _missing(missing)
    program = runtime_home / stage.runtime.paths[0] if stage.runtime and runtime_home else None
    parts = [stage.model.id, stage.model.version, stage.runtime.id if stage.runtime else ""]
    return Engine(
        role=role,
        engine=stage.model.engine,
        program=program,
        model=model_home / stage.model.paths[0],
        files={path: model_home / path for path in stage.model.paths},
        device=stage.device,
        context_tokens=(selection.profile.context_tokens if role is Role.LANGUAGE_MODEL else None),
        identity="|".join(parts),
    )
