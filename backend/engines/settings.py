"""Where the programs and models are. Whoever installs them fills this in; nothing in the engines
looks for a file by itself."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from backend.core.errors import AppError
from backend.core.model import Step
from backend.core.pipeline import Ports
from backend.core.ports import Diarizer, MinutesWriter
from backend.core.terms import for_recogniser
from backend.core.vad import SETTINGS_KEY, SileroVad
from backend.engines.crispasr import CrispAsr
from backend.engines.diarizer import NoDiarizer
from backend.engines.whispercpp import WhisperCpp


@dataclass(frozen=True, slots=True)
class CrispAsrFiles:
    program: Path
    model: Path
    aligner: Path


@dataclass(frozen=True, slots=True)
class WhisperCppFiles:
    program: Path
    model: Path


@dataclass(frozen=True, slots=True)
class EngineSettings:
    vad_model: Path
    crispasr: CrispAsrFiles | None = None
    whispercpp: WhisperCppFiles | None = None
    """Used when `crispasr` is None."""
    cpu: bool = False
    names: tuple[str, ...] = ()
    """The person's list of names, as the person writes them."""


def uses_terms(engine: str | None) -> bool:
    """Whether a model made for `engine` is told the names. This is the one place that says so.
    Whisper is not: on Windows its program receives them garbled, and in meetings they made the
    rest of the text worse (`docs/m0/asr.md` section 7)."""
    return engine == "crispasr"


def build_ports(
    settings: EngineSettings,
    *,
    diarizer: tuple[Diarizer, str] | None = None,
    minutes: tuple[MinutesWriter, str] | None = None,
) -> Ports:
    """`diarizer` and `minutes` each come with the text that names their model and settings
    (`Ports.keys`). Raises `AppError` when nothing can recognise speech."""
    if not (settings.crispasr or settings.whispercpp):
        raise AppError("asr_missing", "尚未安裝語音辨識模型，請先到設定下載。", status=409)
    if files := settings.crispasr:
        recognizer = CrispAsr(files.program, files.model, files.aligner, cpu=settings.cpu)
    else:
        assert settings.whispercpp is not None
        recognizer = WhisperCpp(
            settings.whispercpp.program, settings.whispercpp.model, cpu=settings.cpu
        )
    needed = [settings.vad_model, *recognizer.files]
    if missing := next((file for file in needed if not file.is_file()), None):
        raise AppError(
            "model_missing", f"找不到模型檔案「{missing.name}」，請到設定重新下載。", status=409
        )
    told = uses_terms("crispasr" if settings.crispasr else "whispercpp")
    voices, voices_key = diarizer or (NoDiarizer(), "none")
    writer, writer_key = minutes or (None, "none")
    return Ports(
        vad=SileroVad(settings.vad_model),
        recognizer=recognizer,
        diarizer=voices,
        minutes=writer,
        keys={
            Step.VAD: SETTINGS_KEY,
            Step.ASR: recognizer.key,
            Step.DIARIZE: voices_key,
            Step.MINUTES: writer_key,
        },
        terms=for_recogniser(settings.names) if told else (),
        names=settings.names,
    )
