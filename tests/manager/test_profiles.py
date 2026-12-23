"""Every platform's branch, read on any computer from recorded answers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.manager.hardware import Gpu, Hardware, detect
from backend.manager.platforms import Platform, default_data_folder, detect_platform
from backend.manager.profiles import Role, Selection, select
from backend.manager.registry import Device, load

GIB = 1024
SMI_4090 = "NVIDIA GeForce RTX 4090, 24564, 596.36\r\n"
SMI_TWO = "NVIDIA T400, 2048, 570.86.10\nNVIDIA RTX A4000, 16376, 570.86.10\n"
SMI_NO_CARD = "No devices were found\n"
SMI_NO_MEMORY = "NVIDIA Graphics Device, [N/A], 570.86.10\n"


def answering(**answers: str | None) -> Callable[[Sequence[str]], str | None]:
    """A command runner that knows the answers of `nvidia_smi`, `hw_memsize` and so on."""

    def run(command: Sequence[str]) -> str | None:
        name = command[-1] if "sysctl" in command[0] else "nvidia-smi"
        return answers.get(name.replace(".", "_").replace("-", "_"))

    return run


def pc(tmp_path: Path, platform: Platform, smi: str | None, *, installed: bool = True) -> Hardware:
    """A Windows or Linux computer whose nvidia-smi answers `smi`."""
    place = tmp_path / "System32" / "nvidia-smi.exe"
    if platform is Platform.LINUX_X64:
        place = tmp_path / "bin" / "nvidia-smi"
    if installed:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.touch()
    env = {"SystemRoot": str(tmp_path), "PATH": str(tmp_path / "bin")}
    run = answering(nvidia_smi=smi)
    return detect(platform, env=env, run=run, cards=tmp_path / "drm", ram_mib=lambda: 32 * GIB)


def amd_card(tmp_path: Path, index: int, vendor: str, memory: str) -> None:
    device = tmp_path / "drm" / f"card{index}" / "device"
    device.mkdir(parents=True)
    (device / "vendor").write_text(f"{vendor}\n")
    (device / "mem_info_vram_total").write_text(f"{memory}\n")


def choose(platform: Platform, memory_gb: float | None, driver: str | None = None) -> Selection:
    memory = None if memory_gb is None else round(memory_gb * GIB)
    gpu = None if memory_gb is None else Gpu("card", memory, driver)
    ram = memory if platform is Platform.MACOS_ARM64 else 32 * GIB
    return select(Hardware(platform, gpu, ram), load())


def shape(selection: Selection) -> tuple[str, dict[str, tuple[str, str | None, str]]]:
    return selection.profile.id, {
        role.value: (stage.model.id, stage.runtime.id if stage.runtime else None, stage.device)
        for role, stage in selection.stages.items()
    }


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("win32", "AMD64", Platform.WIN_X64),
        ("darwin", "arm64", Platform.MACOS_ARM64),
        ("linux", "x86_64", Platform.LINUX_X64),
    ],
)
def test_the_supported_computers_are_recognised(
    system: str, machine: str, expected: Platform
) -> None:
    assert detect_platform(system, machine) is expected


@pytest.mark.parametrize(("system", "machine"), [("darwin", "x86_64"), ("linux", "aarch64")])
def test_other_computers_are_told_so(system: str, machine: str) -> None:
    with pytest.raises(AppError) as caught:
        detect_platform(system, machine)
    assert caught.value.code == "unsupported_platform"


def test_each_system_keeps_its_data_where_the_contract_says() -> None:
    home = Path("/home/me")
    env = {"LOCALAPPDATA": "/local"}
    app = "meeting-minutes-ai"
    assert default_data_folder(Platform.WIN_X64, env, home) == Path("/local") / app
    mac = home / "Library" / "Application Support" / app
    assert default_data_folder(Platform.MACOS_ARM64, env, home) == mac
    assert default_data_folder(Platform.LINUX_X64, env, home) == home / ".local" / "share" / app


@pytest.mark.parametrize("platform", [Platform.WIN_X64, Platform.LINUX_X64])
def test_the_nvidia_card_with_the_most_memory_is_used(tmp_path: Path, platform: Platform) -> None:
    assert pc(tmp_path, platform, SMI_4090).gpu == Gpu("NVIDIA GeForce RTX 4090", 24564, "596.36")
    assert pc(tmp_path, platform, SMI_TWO).gpu == Gpu("NVIDIA RTX A4000", 16376, "570.86.10")
    assert pc(tmp_path, platform, SMI_NO_MEMORY).gpu == Gpu(
        "NVIDIA Graphics Device", None, "570.86.10"
    )


@pytest.mark.parametrize("platform", [Platform.WIN_X64, Platform.LINUX_X64])
def test_no_card_is_told_from_a_driver_that_does_not_answer(
    tmp_path: Path, platform: Platform
) -> None:
    silent = pc(tmp_path, platform, None)
    empty = pc(tmp_path, platform, SMI_NO_CARD)

    assert (silent.gpu, silent.probe_failed) == (None, True)
    assert (empty.gpu, empty.probe_failed) == (None, False)
    assert select(silent, load()).reason != select(empty, load()).reason


def test_a_linux_computer_reads_its_amd_card_and_skips_the_others(tmp_path: Path) -> None:
    amd_card(tmp_path, 0, "0x8086", str(512 << 20))
    amd_card(tmp_path, 1, "0x1002", str(16 << 30))
    amd_card(tmp_path, 2, "0x1002", "garbage")

    found = pc(tmp_path, Platform.LINUX_X64, None, installed=False)

    assert found.gpu == Gpu("AMD 顯示卡", 16 * GIB, None)
    assert select(found, load()).stages[Role.LIVE].device is Device.VULKAN


def test_a_mac_shares_its_memory_with_its_gpu() -> None:
    run = answering(hw_memsize="38654705664\n", machdep_cpu_brand_string="Apple M3 Pro\n")

    found = detect(Platform.MACOS_ARM64, run=run)

    assert found == Hardware(Platform.MACOS_ARM64, Gpu("Apple M3 Pro", 36 * GIB, None), 36 * GIB)


def test_a_mac_whose_memory_cannot_be_read_uses_the_cpu() -> None:
    found = detect(Platform.MACOS_ARM64, run=answering())
    assert select(found, load()).profile.id == "cpu"


@pytest.mark.parametrize(
    ("platform", "sizes"),
    [
        (
            Platform.WIN_X64,
            {
                24: "largest",
                20: "largest",
                16: "large",
                12: "large",
                10: "medium",
                8: "medium",
                6: "small",
            },
        ),
        (
            Platform.LINUX_X64,
            {24: "largest", 16: "large", 11: "large", 8: "medium", 4: "small", 2: "cpu"},
        ),
        (
            Platform.MACOS_ARM64,
            {128: "largest", 64: "large", 32: "large", 24: "medium", 16: "medium", 8: "small"},
        ),
    ],
)
def test_memory_decides_the_profile(platform: Platform, sizes: dict[int, str]) -> None:
    assert {size: choose(platform, size).profile.id for size in sizes} == sizes


def test_a_large_windows_card_runs_everything_on_cuda() -> None:
    llama = "llama.cpp-b12068-win-cuda12.4"
    assert shape(choose(Platform.WIN_X64, 24, "596.36")) == (
        "largest",
        {
            "recognizer": ("qwen3-asr-1.7b-q8_0", "crispasr-v0.8.49-win-cuda", "cuda"),
            "aligner": ("qwen3-forced-aligner-0.6b-q8_0", "crispasr-v0.8.49-win-cuda", "cuda"),
            "live": ("qwen3-asr-1.7b-q8_0", "crispasr-v0.8.49-win-cuda", "cuda"),
            "vad": ("silero-vad-onnx-v6.2.3", None, "cpu"),
            "diarization": ("nemotron-3-diarization-int8", None, "cpu"),
            "language_model": ("qwen3.8-27b-ud-q4_k_s", llama, "cuda"),
        },
    )


@pytest.mark.parametrize(
    ("platform", "memory_gb", "device"),
    [
        (Platform.WIN_X64, 8, "cuda"),
        (Platform.LINUX_X64, 8, "vulkan"),
        (Platform.MACOS_ARM64, 16, "metal"),
    ],
)
def test_an_ordinary_computer_recognises_with_the_small_qwen(
    platform: Platform, memory_gb: int, device: str
) -> None:
    models = {
        role: (model, on) for role, (model, _, on) in shape(choose(platform, memory_gb))[1].items()
    }

    assert models["recognizer"] == models["live"] == ("qwen3-asr-1.7b-q4_k-imatrix", device)
    assert models["aligner"] == ("qwen3-forced-aligner-0.6b-q8_0", device)


def test_a_small_mac_recognises_on_metal_and_writes_with_the_gpu_off() -> None:
    whisper = ("whisper-large-v3-turbo", "whispercpp-b5454-macos-metal", "metal")
    selection = choose(Platform.MACOS_ARM64, 8)

    assert shape(selection) == (
        "small",
        {
            "recognizer": whisper,
            "live": ("whisper-large-v3-turbo", "crispasr-v0.8.49-macos-metal", "metal"),
            "vad": ("silero-vad-onnx-v6.2.3", None, "cpu"),
            "diarization": ("nemotron-3-diarization-int8", None, "cpu"),
            "language_model": ("qwen3.5-9b-q4_k_m", "llama.cpp-b12068-macos-metal", "cpu"),
        },
    )
    assert any("記憶體少於" in warning for warning in selection.warnings)


@pytest.mark.parametrize(
    ("platform", "name"), [(Platform.WIN_X64, "win"), (Platform.LINUX_X64, "linux")]
)
def test_without_a_card_everything_runs_on_the_cpu_and_live_captions_are_said_to_be_off(
    platform: Platform, name: str
) -> None:
    selection = choose(platform, None)

    assert shape(selection) == (
        "cpu",
        {
            "recognizer": ("whisper-large-v3-turbo", f"whispercpp-b5454-{name}-cpu", "cpu"),
            "vad": ("silero-vad-onnx-v6.2.3", None, "cpu"),
            "diarization": ("nemotron-3-diarization-int8", None, "cpu"),
            "language_model": ("qwen3.5-9b-q4_k_m", f"llama.cpp-b12068-{name}-cpu", "cpu"),
        },
    )
    assert any("即時字幕" in warning for warning in selection.warnings)


def test_an_old_nvidia_driver_gives_the_profile_it_can_run_and_says_what_to_update() -> None:
    between = choose(Platform.WIN_X64, 24, "560.94")
    old = choose(Platform.WIN_X64, 24, "551.9")

    assert between.profile.id == "medium-whisper"
    assert between.stages[Role.RECOGNIZER].device is Device.CUDA
    assert Role.LIVE not in between.stages
    assert [("570.65" in w, "即時字幕" in w) for w in between.warnings] == [
        (True, False),
        (True, True),
    ]
    assert old.profile.id == "cpu"
    assert choose(Platform.WIN_X64, 24, "570.65").profile.id == "largest"
