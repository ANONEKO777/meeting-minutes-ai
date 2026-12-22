from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from backend.manager.platforms import Platform
from backend.manager.registry import REGISTRY_FILE, Device, load


def raw() -> dict[str, Any]:
    return json.loads(REGISTRY_FILE.read_text("utf-8"))


def loads(tmp_path: Path, table: dict[str, Any]) -> bool:
    file = tmp_path / "registry.json"
    file.write_text(json.dumps(table), "utf-8")
    try:
        load(file)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    ("platform", "programs"),
    [
        (
            Platform.WIN_X64,
            {
                ("whispercpp", Device.CUDA),
                ("whispercpp", Device.CPU),
                ("crispasr", Device.CUDA),
                ("llama.cpp", Device.CUDA),
                ("llama.cpp", Device.CPU),
            },
        ),
        (
            Platform.MACOS_ARM64,
            {
                ("whispercpp", Device.METAL),
                ("crispasr", Device.METAL),
                ("llama.cpp", Device.METAL),
            },
        ),
        (
            Platform.LINUX_X64,
            {
                ("whispercpp", Device.VULKAN),
                ("whispercpp", Device.CPU),
                ("crispasr", Device.VULKAN),
                ("llama.cpp", Device.VULKAN),
                ("llama.cpp", Device.CPU),
            },
        ),
    ],
)
def test_each_platform_has_its_programs(
    platform: Platform, programs: set[tuple[str, Device]]
) -> None:
    here = load().on(platform)

    assert {(r.engine, r.backend) for r in here.runtimes} == programs
    inside = {r.engine for r in here.runtimes if r.ships_in_app}
    assert inside == (set() if platform is Platform.WIN_X64 else {"whispercpp"})


def test_a_row_that_could_leave_its_folder_or_skip_its_check_is_refused(tmp_path: Path) -> None:
    assert loads(tmp_path, raw())
    bad: list[tuple[str, object]] = [
        ("name", "../x"),
        ("name", ".."),
        ("name", "C:x"),
        ("url", "http://example.com/x"),
        ("sha256", "abc"),
        ("size_bytes", 0),
        ("size_bytes", "12"),
    ]
    for key, value in bad:
        table = raw()
        table["models"][0]["files"][0][key] = value
        if key == "name":
            table["models"][0]["paths"] = [value]
        assert not loads(tmp_path, table), (key, value)
    for path in ("../x", "a/../b", "/x", "a\\b", "a//b"):
        table = raw()
        table["runtimes"][0]["paths"] = [path]
        assert not loads(tmp_path, table), path


def test_a_model_that_no_program_of_its_platform_runs_is_refused(tmp_path: Path) -> None:
    table = raw()
    table["models"][0]["engine"] = "sherpa-onnx"
    assert not loads(tmp_path, table)
