"""Which models a computer runs, by the memory of its graphics card.

Only one model is loaded at a time, so a profile needs room for its largest one and not for the sum.
GPU memory of each model, with where the figure comes from:

- whisper large-v3-turbo about 2.3 GB, Qwen3-ASR about 4.6 GB, the smaller one about 3.5 GB, and the
  aligner, which runs after the recogniser has ended, about 3.5 GB: measured with CUDA on Windows
  (docs/m0/asr.md).
- Qwen3.5 9B 5,890 MiB and Qwen3.8 27B 15,030 MiB, with 8192 tokens of context: measured with
  CUDA on Windows (docs/m0/minutes.md).
- The same models on Metal and Vulkan: nobody measured them. The CUDA figures are assumed.

The limits below are those figures plus room for the desktop and other programs. 7168 MiB, both Mac
limits of 15000 and 32000 MiB, and the 15000 MiB of RAM come from speech-subtitle-ai. The others are
inferred. A Mac gets the 27B only from 96 GB, because the chips below that read their memory too
slowly for a model of that size.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from backend.manager.hardware import Hardware
from backend.manager.platforms import Platform
from backend.manager.registry import Asset, Device, Model, Registry, Runtime

WHISPER = "whisper-large-v3-turbo"
QWEN_ASR = "qwen3-asr-1.7b-q8_0"
QWEN_ASR_SMALL = "qwen3-asr-1.7b-q4_k-imatrix"
QWEN_ALIGNER = "qwen3-forced-aligner-0.6b-q8_0"
QWEN_9B = "qwen3.5-9b-q4_k_m"
QWEN_27B = "qwen3.8-27b-ud-q4_k_s"
SILERO = "silero-vad-onnx-v6.2.3"
NEMOTRON = "nemotron-3-diarization-int8"
LLM_ON_CPU_RAM_MIB = 15_000
CONTEXT_TOKENS = 8_192
"""Room for the largest request of the minutes writer and its reply."""


class Role(StrEnum):
    RECOGNIZER = "recognizer"
    ALIGNER = "aligner"
    LIVE = "live"
    VAD = "vad"
    LANGUAGE_MODEL = "language_model"
    DIARIZATION = "diarization"


@dataclass(frozen=True, slots=True)
class Profile:
    id: str
    label: str
    card_mib: int
    """The least memory of a graphics card."""
    mac_mib: int
    """The least memory of a Mac, which its GPU shares with everything else."""
    recognizer: str
    aligner: str | None
    live: str | None
    """The model the profile has for the transcript, so captions need no download of their own.
    None where no recogniser keeps up with speech: speech-subtitle-ai measured about 10 seconds
    of CPU for each 5 seconds of sound."""
    recognizer_on_gpu: bool
    language_model: str
    llm_on_gpu: bool


_QWEN = (QWEN_ASR, QWEN_ALIGNER, QWEN_ASR)
_QWEN_SMALL = (QWEN_ASR_SMALL, QWEN_ALIGNER, QWEN_ASR_SMALL)
_WHISPER = (WHISPER, None, WHISPER)

PROFILES = (
    Profile("largest", "頂級", 18_000, 90_000, *_QWEN, True, QWEN_27B, True),
    Profile("large", "高階", 11_000, 32_000, *_QWEN, True, QWEN_9B, True),
    Profile("medium", "標準", 7_168, 15_000, *_QWEN_SMALL, True, QWEN_9B, True),
    Profile("medium-whisper", "標準（Whisper）", 7_168, 15_000, *_WHISPER, True, QWEN_9B, True),
    Profile("small", "精簡", 3_800, 7_500, *_WHISPER, True, QWEN_9B, False),
    Profile("cpu", "只用 CPU", 0, 0, WHISPER, None, None, False, QWEN_9B, False),
)
"""From the most demanding to the one that runs anywhere. `medium-whisper` is for a card that has
the memory for `medium` and a driver too old for CrispASR."""

_GPU_DEVICE = {
    Platform.WIN_X64: Device.CUDA,
    Platform.MACOS_ARM64: Device.METAL,
    Platform.LINUX_X64: Device.VULKAN,
}


@dataclass(frozen=True, slots=True)
class Stage:
    model: Model
    runtime: Runtime | None
    """None when the backend opens the model itself."""
    device: Device


@dataclass(frozen=True, slots=True)
class Selection:
    profile: Profile
    stages: Mapping[Role, Stage]
    reason: str
    warnings: tuple[str, ...]

    @property
    def assets(self) -> tuple[Asset, ...]:
        """Everything the profile runs, each once."""
        found: dict[str, Asset] = {}
        for stage in self.stages.values():
            for asset in (stage.model, stage.runtime):
                if asset is not None:
                    found[asset.id] = asset
        return tuple(found.values())


CAPTIONS_ENGINE = "crispasr"
"""Runs the captions with either model. Its server takes a key and refuses web pages, and the one
of whisper.cpp does neither."""


def _stage(model: Model, engine: str | None, wanted: Device, registry: Registry) -> Stage:
    if engine is None:
        return Stage(model, None, Device.CPU)
    builds = {r.backend: r for r in registry.runtimes if r.engine == engine}
    if wanted in builds:
        return Stage(model, builds[wanted], wanted)
    # A Mac has one build, which also runs with its GPU off.
    build = builds.get(Device.CPU) or next(iter(builds.values()))
    return Stage(model, build, Device.CPU)


def _stages(profile: Profile, platform: Platform, registry: Registry) -> Mapping[Role, Stage]:
    gpu = _GPU_DEVICE[platform]
    asr_device = gpu if profile.recognizer_on_gpu else Device.CPU
    llm_device = gpu if profile.llm_on_gpu else Device.CPU
    wanted: dict[Role, tuple[Model | None, Device]] = {
        Role.RECOGNIZER: (registry.model(profile.recognizer), asr_device),
        Role.ALIGNER: (registry.model(profile.aligner) if profile.aligner else None, asr_device),
        Role.LIVE: (registry.model(profile.live) if profile.live else None, asr_device),
        Role.VAD: (registry.model(SILERO), Device.CPU),
        Role.LANGUAGE_MODEL: (registry.model(profile.language_model), llm_device),
        Role.DIARIZATION: (registry.model(NEMOTRON), Device.CPU),
    }
    return {
        role: _stage(
            model, CAPTIONS_ENGINE if role is Role.LIVE else model.engine, device, registry
        )
        for role, (model, device) in wanted.items()
        if model is not None
    }


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _newer_driver_needed(stages: Iterable[Stage], driver: str | None) -> str | None:
    if driver is None:
        return None
    needed = [s.runtime.min_driver for s in stages if s.runtime and s.runtime.min_driver]
    newest = max(needed, key=_numbers, default=None)
    return newest if newest and _numbers(newest) > _numbers(driver) else None


def _reason(hardware: Hardware, profile: Profile) -> str:
    gpu = hardware.gpu
    mac = hardware.platform is Platform.MACOS_ARM64
    if hardware.probe_failed:
        return "顯示卡驅動程式沒有回應，所以先用 CPU。請重新開機或更新驅動程式，再重開這個 App。"
    if gpu is None:
        cards = (
            "NVIDIA 或 AMD 顯示卡" if hardware.platform is Platform.LINUX_X64 else "NVIDIA 顯示卡"
        )
        return f"沒有偵測到 {cards}，所以用 CPU。"
    memory = "記憶體" if mac else "顯示記憶體"
    if gpu.memory_mib is None:
        return f"讀不到 {gpu.name} 的{memory}大小，所以用 CPU。"
    size = f"{gpu.name} 有 {gpu.memory_mib / 1024:.0f} GB {memory}"
    return f"{size}，適合「{profile.label}」設定。"


def select(hardware: Hardware, registry: Registry) -> Selection:
    """The first profile that the memory and the driver of this computer allow. A driver that is
    only too old for captions costs the captions, not the profile."""
    registry = registry.on(hardware.platform)
    gpu = hardware.gpu
    memory = (gpu.memory_mib if gpu else None) or 0
    mac = hardware.platform is Platform.MACOS_ARM64
    warnings: list[str] = []
    fitting = [p for p in PROFILES if memory >= (p.mac_mib if mac else p.card_mib)]
    profile = fitting[0]
    driver = gpu.driver if gpu else None

    def needed_by(stages: Mapping[Role, Stage]) -> str | None:
        return _newer_driver_needed((s for r, s in stages.items() if r is not Role.LIVE), driver)

    stages = _stages(profile, hardware.platform, registry)
    needed = needed_by(stages)
    if needed is not None:
        warnings.append(f"NVIDIA 驅動程式要更新到 {needed} 以上，才能用「{profile.label}」設定。")
        for profile in fitting[1:]:
            stages = _stages(profile, hardware.platform, registry)
            if needed_by(stages) is None:
                break
    captions = stages.get(Role.LIVE)
    if captions and (needed := _newer_driver_needed([captions], driver)):
        stages = {role: stage for role, stage in stages.items() if role is not Role.LIVE}
        warnings.append(f"NVIDIA 驅動程式要更新到 {needed} 以上，才能在會議中顯示即時字幕。")
    elif captions is None:
        warnings.append("這台電腦不能在會議中顯示即時字幕。錄音停止後仍會產生逐字稿。")
    ram = hardware.ram_mib
    llm_on_cpu = stages[Role.LANGUAGE_MODEL].device is Device.CPU
    if llm_on_cpu and ram is not None and ram < LLM_ON_CPU_RAM_MIB:
        warnings.append("記憶體少於 16 GB，產生會議紀錄時可能很慢，請先關閉其他程式。")
    return Selection(profile, stages, _reason(hardware, profile), tuple(warnings))
