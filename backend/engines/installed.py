"""The engines of a run, from what the model manager has installed."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from backend.core.pipeline import Ports
from backend.engines.settings import CrispAsrFiles, EngineSettings, WhisperCppFiles, build_ports
from backend.live.service import LiveFiles
from backend.manager.profiles import Role
from backend.manager.registry import Device
from backend.manager.resolve import Engine

Find = Callable[[Role], Engine]
"""`resolve` of the model manager, for one data folder."""


def installed_ports(find: Find) -> Ports:
    """Raises `AppError` when a program or model that every run needs is not installed."""
    return build_ports(_speech(find))


def caption_files(find: Find) -> LiveFiles:
    """Raises `AppError` when captions are not possible here or their model is not installed."""
    recognizer, vad = find(Role.LIVE), find(Role.VAD)
    return LiveFiles(
        crispasr=_program(recognizer),
        asr_model=recognizer.model,
        vad_model=vad.model,
        family="whisper" if recognizer.engine == "whispercpp" else "qwen3",
        gpu=recognizer.device is not Device.CPU,
    )


def _speech(find: Find) -> EngineSettings:
    vad = find(Role.VAD)
    recognizer = find(Role.RECOGNIZER)
    program = _program(recognizer)
    cpu = recognizer.device is Device.CPU
    match recognizer.engine:
        case "crispasr":
            aligner = find(Role.ALIGNER)
            files = CrispAsrFiles(program, recognizer.model, aligner.model)
            return EngineSettings(vad.model, crispasr=files, cpu=cpu)
        case "whispercpp":
            files = WhisperCppFiles(program, recognizer.model)
            return EngineSettings(vad.model, whispercpp=files, cpu=cpu)
        case other:
            raise ValueError(f"the registry gives {other!r} as a speech recogniser")


def _program(engine: Engine) -> Path:
    assert engine.program is not None, f"{engine.role} has a model without a program"
    return engine.program
