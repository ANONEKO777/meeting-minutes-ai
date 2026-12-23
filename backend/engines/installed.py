"""The engines of a run, from what the model manager has installed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from backend.core.errors import AppError
from backend.core.pipeline import Ports
from backend.core.ports import Diarizer, MinutesWriter
from backend.core.terms import for_recogniser
from backend.engines.nemotron import SETTINGS_KEY, NemotronDiarizer
from backend.engines.settings import (
    CrispAsrFiles,
    EngineSettings,
    WhisperCppFiles,
    build_ports,
    uses_terms,
)
from backend.live.service import LiveFiles
from backend.llm.server import LlamaSetup
from backend.manager.profiles import Role
from backend.manager.registry import Device
from backend.manager.resolve import Engine
from backend.minutes.writer import LlamaMinutesWriter

Find = Callable[[Role], Engine]
"""`resolve` of the model manager, for one data folder."""


def installed_ports(find: Find, logs: Path, names: tuple[str, ...] = ()) -> Ports:
    """Raises `AppError` when a program or model that every run needs is not installed. Without the
    language model a run still gives a transcript, and skips the minutes."""
    speech = replace(_speech(find), names=names)
    return build_ports(speech, diarizer=_diarizer(find), minutes=_minutes(find, logs))


def _diarizer(find: Find) -> tuple[Diarizer, str] | None:
    engine = _installed(find, Role.DIARIZATION)
    return engine and (NemotronDiarizer(engine.model), f"{engine.identity}|{SETTINGS_KEY}")


def _installed(find: Find, role: Role) -> Engine | None:
    try:
        return find(role)
    except AppError as exc:
        if exc.code != "engine_missing":
            raise
        return None


def _minutes(find: Find, logs: Path) -> tuple[MinutesWriter, str] | None:
    engine = _installed(find, Role.LANGUAGE_MODEL)
    if engine is None:
        return None
    assert engine.context_tokens is not None
    setup = LlamaSetup(
        exe=_program(engine),
        gguf=engine.model,
        log_path=logs / "llama-server.txt",
        context_tokens=engine.context_tokens,
        extra_args=("-ngl", "0") if engine.device is Device.CPU else (),
    )
    return LlamaMinutesWriter(setup), f"{engine.identity}|{engine.context_tokens}"


def caption_files(find: Find, names: tuple[str, ...] = ()) -> LiveFiles:
    """Raises `AppError` when captions are not possible here or their model is not installed."""
    recognizer, vad = find(Role.LIVE), find(Role.VAD)
    return LiveFiles(
        crispasr=_program(recognizer),
        asr_model=recognizer.model,
        vad_model=vad.model,
        family="whisper" if recognizer.engine == "whispercpp" else "qwen3",
        gpu=recognizer.device is not Device.CPU,
        terms=for_recogniser(names) if uses_terms(recognizer.engine) else (),
        names=names,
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
