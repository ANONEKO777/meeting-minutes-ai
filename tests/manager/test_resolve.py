from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.core.errors import AppError
from backend.manager.folders import Folders, home_of
from backend.manager.hardware import Gpu, Hardware
from backend.manager.platforms import Platform
from backend.manager.profiles import Role, select
from backend.manager.registry import REGISTRY_FILE, Asset, Device, Registry
from backend.manager.resolve import Engine, resolve

PC = Hardware(Platform.WIN_X64, Gpu("RTX 4090", 24564, "596.36"), 65536)
MAC = Hardware(Platform.MACOS_ARM64, Gpu("Apple M3", 16384, None), 16384)
NO_CARD = Hardware(Platform.LINUX_X64, None, 32768)
LIBRARY = "cudart64_12.dll"


def tiny(table: dict[str, Any]) -> Registry:
    """The registry in `table` with every download four bytes long, so a test can install it."""
    for row in table["models"] + table["runtimes"]:
        for file in row["files"]:
            file["size_bytes"] = 4
    return Registry.model_validate_json(json.dumps(table))


def shipped() -> dict[str, Any]:
    return json.loads(REGISTRY_FILE.read_text("utf-8"))


REGISTRY = tiny(shipped())


def put(asset: Asset, root: Path) -> None:
    for path in asset.paths:
        place = home_of(asset, root) / path
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(b"1234")


def failure(role: Role, folders: Folders, hardware: Hardware = PC) -> AppError:
    with pytest.raises(AppError) as caught:
        resolve(role, folders, hardware=hardware, registry=REGISTRY)
    return caught.value


def test_the_program_and_the_model_of_a_job_are_named(tmp_path: Path) -> None:
    for asset in select(PC, REGISTRY).assets:
        put(asset, tmp_path)
    folders = Folders(tmp_path)

    final = resolve(Role.RECOGNIZER, folders, hardware=PC, registry=REGISTRY)
    writer = resolve(Role.LANGUAGE_MODEL, folders, hardware=PC, registry=REGISTRY)
    vad = resolve(Role.VAD, folders, hardware=PC, registry=REGISTRY)

    crispasr = tmp_path / "runtimes/crispasr-v0.8.49-win-cuda/crispasr-windows-x86_64-cuda"
    assert (final.engine, final.device) == ("crispasr", Device.CUDA)
    assert final.program == crispasr / "crispasr.exe"
    assert final.model == tmp_path / "models/qwen3-asr-1.7b-q8_0/qwen3-asr-1.7b-q8_0.gguf"
    assert writer.context_tokens == 16_384
    assert (vad.engine, vad.program) == (None, None)


def test_what_is_missing_is_named(tmp_path: Path) -> None:
    folders = Folders(tmp_path)
    both = failure(Role.LANGUAGE_MODEL, folders)
    assert both.code == "engine_missing"
    assert "Qwen3 8B" in both.message
    assert "llama.cpp" in both.message

    put(REGISTRY.model("qwen3-8b-q4_k_m"), tmp_path)
    program_only = failure(Role.LANGUAGE_MODEL, folders)
    assert "Qwen3 8B" not in program_only.message


def test_a_program_without_one_of_its_libraries_is_not_installed(tmp_path: Path) -> None:
    for asset in select(PC, REGISTRY).assets:
        put(asset, tmp_path)
    (tmp_path / "runtimes/llama.cpp-b12068-win-cuda12.4" / LIBRARY).unlink()

    assert failure(Role.LANGUAGE_MODEL, Folders(tmp_path)).code == "engine_missing"


def test_a_model_of_another_size_is_not_installed(tmp_path: Path) -> None:
    file = tmp_path / "models/silero-vad-onnx-v6.2.3/silero_vad.onnx"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"cut short")
    assert failure(Role.VAD, Folders(tmp_path)).code == "engine_missing"


def test_a_read_only_folder_fills_in_what_the_data_folder_lacks(tmp_path: Path) -> None:
    own, shared = tmp_path / "own", tmp_path / "shared"
    silero = REGISTRY.model("silero-vad-onnx-v6.2.3")
    put(silero, shared)
    folders = Folders(own, read_only=shared)

    assert resolve(Role.VAD, folders, hardware=PC, registry=REGISTRY).model.is_relative_to(shared)
    assert not own.exists()
    put(silero, own)
    assert resolve(Role.VAD, folders, hardware=PC, registry=REGISTRY).model.is_relative_to(own)


def test_a_mac_finds_the_whisper_program_inside_the_app_and_captions_use_crispasr(
    tmp_path: Path,
) -> None:
    data, bundle = tmp_path / "data", tmp_path / "bundle"
    put(REGISTRY.model("whisper-large-v3-turbo"), data)
    folders = Folders(data, bundle=bundle)
    assert failure(Role.RECOGNIZER, folders, MAC).code == "app_incomplete"

    program = bundle / "runtimes/whispercpp-b5454-macos-metal/whisper-cli"
    program.parent.mkdir(parents=True)
    program.touch()

    recognizer = resolve(Role.RECOGNIZER, folders, hardware=MAC, registry=REGISTRY)
    assert (recognizer.program, recognizer.device) == (program, Device.METAL)
    assert "CrispASR" in failure(Role.LIVE, folders, MAC).message


def test_a_job_this_computer_cannot_do_is_told_from_a_missing_download(tmp_path: Path) -> None:
    folders = Folders(tmp_path)
    assert failure(Role.LIVE, folders, NO_CARD).code == "live_unavailable"
    assert failure(Role.ALIGNER, folders, MAC).code == "aligner_unavailable"
    assert failure(Role.DIARIZATION, folders).code == "diarization_unavailable"


def file_row(name: str, **more: int) -> dict[str, Any]:
    url = f"https://example.com/{name}"
    return {"name": name, "url": url, "sha256": "0" * 64, "size_bytes": 4, **more}


def with_diarization() -> Registry:
    """The shipped registry with rows a study could add: other files on a Mac than elsewhere, and
    a program for the Mac only."""
    table = shipped()
    common = {
        "name": "diarizer",
        "purpose": "分辨說話者",
        "version": "1",
        "licenses": [
            {"name": "MIT", "url": "https://example.com/a"},
            {"name": "Apache-2.0", "url": "https://example.com/b"},
        ],
    }
    model = {**common, "kind": "diarization"}
    names = ["segmentation.onnx", "embedding.onnx"]
    table["models"] += [
        {
            **model,
            "id": "diarizer-onnx",
            "platforms": ["win-x64", "linux-x64"],
            "files": [file_row(name) for name in names],
            "paths": names,
            "engine": None,
        },
        {
            **model,
            "id": "diarizer-mac",
            "platforms": ["macos-arm64"],
            "files": [file_row("mac.tar.bz2", unpacked_bytes=8)],
            "paths": ["mac/segmentation.onnx", "mac/embedding.onnx"],
            "engine": "sherpa-onnx",
        },
    ]
    table["runtimes"].append(
        {
            **common,
            "id": "sherpa-onnx-mac",
            "platforms": ["macos-arm64"],
            "files": [file_row("sherpa.tar.bz2", unpacked_bytes=8)],
            "paths": ["bin/sherpa-diarize"],
            "engine": "sherpa-onnx",
            "backend": "cpu",
            "min_driver": None,
        }
    )
    return tiny(table)


def test_a_diarizer_is_added_by_data_alone_with_other_files_on_each_platform(
    tmp_path: Path,
) -> None:
    registry = with_diarization()

    def diarizer(hardware: Hardware) -> Engine:
        root = tmp_path / hardware.platform
        for asset in select(hardware, registry).assets:
            if asset.name == "diarizer":
                put(asset, root)
        return resolve(Role.DIARIZATION, Folders(root), hardware=hardware, registry=registry)

    for hardware in (PC, NO_CARD):
        found = diarizer(hardware)
        assert found.program is None
        assert sorted(path.name for path in found.files.values()) == [
            "embedding.onnx",
            "segmentation.onnx",
        ]
        assert all(path.is_file() for path in found.files.values())

    mac = diarizer(MAC)
    assert mac.program == tmp_path / "macos-arm64/runtimes/sherpa-onnx-mac/bin/sherpa-diarize"
    assert mac.device is Device.CPU
    assert set(mac.files) == {"mac/segmentation.onnx", "mac/embedding.onnx"}
