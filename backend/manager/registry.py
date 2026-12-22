"""The models and programs the app can use, read from `registry.json`.

An installed asset is recognised by its files, not by a record of the install. So an asset whose
content changes needs a new `id`: under the old one, an earlier download would pass for it.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from backend.manager.platforms import Platform

REGISTRY_FILE = Path(__file__).with_name("registry.json")


def _no_dot_segments(path: str) -> str:
    if any(not segment.strip(" .") for segment in path.split("/")):
        raise ValueError(f"{path!r} is not a plain relative path")
    return path


_PlainPath = AfterValidator(_no_dot_segments)
Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]
FileName = Annotated[str, Field(pattern=r"^[^/\\:]+$"), _PlainPath]
RelativePath = Annotated[str, Field(pattern=r"^[^/\\:]+(?:/[^/\\:]+)*$"), _PlainPath]
# Loopback is for the tests' own server. Everything else needs TLS.
Url = Annotated[str, Field(pattern=r"^(?:https://|http://127\.0\.0\.1:)\S+$")]
Text = Annotated[str, Field(min_length=1)]
Count = Annotated[int, Field(gt=0)]


class Kind(StrEnum):
    ASR = "asr"
    ALIGNER = "aligner"
    VAD = "vad"
    LLM = "llm"
    DIARIZATION = "diarization"


class Device(StrEnum):
    CUDA = "cuda"
    METAL = "metal"
    VULKAN = "vulkan"
    CPU = "cpu"


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class License(_Row):
    name: Text
    url: Url


class File(_Row):
    name: FileName
    url: Url
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    size_bytes: Count
    unpacked_bytes: Count | None = None
    """Set for an archive, which is unpacked into the asset's folder and then deleted."""

    @property
    def is_archive(self) -> bool:
        return self.unpacked_bytes is not None


class Asset(_Row):
    id: Id
    name: Text
    purpose: Text
    """What it does, in Traditional Chinese."""
    version: Text
    platforms: Annotated[tuple[Platform, ...], Field(min_length=1)]
    licenses: Annotated[tuple[License, ...], Field(min_length=1)]
    files: tuple[File, ...]
    paths: Annotated[tuple[RelativePath, ...], Field(min_length=1)]
    """What the asset's folder must hold once it is installed, the main file first."""

    @property
    def download_bytes(self) -> int:
        return sum(file.size_bytes for file in self.files)

    @property
    def installed_bytes(self) -> int:
        return sum(file.unpacked_bytes or file.size_bytes for file in self.files)

    @model_validator(mode="after")
    def _plain_files_are_paths(self) -> Self:
        plain = {file.name for file in self.files if not file.is_archive}
        if not plain <= set(self.paths):
            raise ValueError(f"{self.id}: every file that is not an archive belongs in paths")
        if len({file.name for file in self.files}) != len(self.files):
            raise ValueError(f"{self.id}: two files have one name")
        return self


class Model(Asset):
    kind: Kind
    engine: Id | None
    """The engine of the runtime that runs it, or None when the backend opens the file itself."""
    memory_mib: Count | None
    """GPU memory it was measured to use, or None when nobody measured it."""

    @model_validator(mode="after")
    def _is_downloaded(self) -> Self:
        if not self.files:
            raise ValueError(f"{self.id}: a model needs files")
        return self


class Runtime(Asset):
    engine: Id
    backend: Device
    min_driver: Annotated[str, Field(pattern=r"^\d+(\.\d+)+$")] | None

    @property
    def ships_in_app(self) -> bool:
        """Nobody publishes this build, so the installer carries it and there is no download."""
        return not self.files


class Registry(_Row):
    schema_version: Literal[1]
    models: tuple[Model, ...]
    runtimes: tuple[Runtime, ...]

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        ids = [asset.id for asset in self.assets]
        if len(set(ids)) != len(ids):
            raise ValueError("two assets have one id")
        for platform in Platform:
            engines = {r.engine for r in self.runtimes if platform in r.platforms}
            for model in self.models:
                if platform in model.platforms and model.engine and model.engine not in engines:
                    raise ValueError(f"{model.id}: no {model.engine} runtime for {platform}")
        return self

    @property
    def assets(self) -> tuple[Asset, ...]:
        return (*self.models, *self.runtimes)

    def on(self, platform: Platform) -> Registry:
        """The part of the registry a computer of `platform` can use."""
        models = tuple(m for m in self.models if platform in m.platforms)
        runtimes = tuple(r for r in self.runtimes if platform in r.platforms)
        return self.model_copy(update={"models": models, "runtimes": runtimes})

    def model(self, model_id: str) -> Model:
        return next(model for model in self.models if model.id == model_id)


def load(path: Path = REGISTRY_FILE) -> Registry:
    return Registry.model_validate_json(path.read_text(encoding="utf-8"))
