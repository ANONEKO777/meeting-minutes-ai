from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.core.model import Step
from backend.engines.crispasr import CrispAsr
from backend.engines.installed import caption_files, installed_ports
from backend.engines.nemotron import NemotronDiarizer
from backend.engines.whispercpp import WhisperCpp
from backend.manager.folders import Folders
from backend.manager.hardware import Hardware
from backend.manager.profiles import Role, select
from backend.manager.resolve import Engine, resolve
from backend.minutes.writer import LlamaMinutesWriter
from tests.manager.test_resolve import MAC, NO_CARD, PC, REGISTRY, SMALL_MAC, put


def finder(root: Path, hardware: Hardware) -> Callable[[Role], Engine]:
    return lambda role: resolve(role, Folders(root), hardware=hardware, registry=REGISTRY)


@pytest.mark.parametrize(("hardware", "recognizer"), [(PC, CrispAsr), (NO_CARD, WhisperCpp)])
def test_a_run_uses_the_recogniser_that_suits_the_computer(
    tmp_path: Path, hardware: Hardware, recognizer: type
) -> None:
    for asset in select(hardware, REGISTRY).assets:
        put(asset, tmp_path)

    assert isinstance(installed_ports(finder(tmp_path, hardware), tmp_path).recognizer, recognizer)


@pytest.mark.parametrize(
    ("hardware", "family"), [(PC, "qwen3"), (MAC, "qwen3"), (SMALL_MAC, "whisper")]
)
def test_captions_run_the_model_of_the_transcript_in_crispasr(
    tmp_path: Path, hardware: Hardware, family: str
) -> None:
    for asset in select(hardware, REGISTRY).assets:
        put(asset, tmp_path)
    find = finder(tmp_path, hardware)

    files = caption_files(find)

    assert files.asr_model == find(Role.RECOGNIZER).model
    assert (files.crispasr.stem, files.family, files.gpu) == ("crispasr", family, True)


@pytest.mark.parametrize(
    ("hardware", "told"), [(PC, ("Jira", "钟小明")), (NO_CARD, ()), (SMALL_MAC, ())]
)
def test_only_a_recogniser_that_gains_from_the_names_is_told_them(
    tmp_path: Path, hardware: Hardware, told: tuple[str, ...]
) -> None:
    for asset in select(hardware, REGISTRY).assets:
        put(asset, tmp_path)
    names = ("鍾小明", "Jira")

    ports = installed_ports(finder(tmp_path, hardware), tmp_path, names)

    assert (ports.terms, ports.names) == (told, names)
    if hardware is not NO_CARD:
        captions = caption_files(finder(tmp_path, hardware), names)
        assert (captions.terms, captions.names) == (told, names)


def test_a_run_without_its_models_says_which_to_download(tmp_path: Path) -> None:
    with pytest.raises(AppError) as missing:
        installed_ports(finder(tmp_path, PC), tmp_path)
    assert (missing.value.code, "Silero VAD" in missing.value.message) == ("engine_missing", True)


def test_a_run_tells_voices_apart_once_the_model_for_it_is_installed(tmp_path: Path) -> None:
    voices = select(PC, REGISTRY).stages[Role.DIARIZATION].model
    for asset in select(PC, REGISTRY).assets:
        if asset is not voices:
            put(asset, tmp_path)
    without = installed_ports(finder(tmp_path, PC), tmp_path)

    put(voices, tmp_path)
    with_it = installed_ports(finder(tmp_path, PC), tmp_path)

    assert isinstance(with_it.diarizer, NemotronDiarizer)
    assert with_it.keys[Step.DIARIZE] != without.keys[Step.DIARIZE]


def test_a_run_without_the_language_model_gives_a_transcript_and_no_minutes(tmp_path: Path) -> None:
    language_model = select(PC, REGISTRY).stages[Role.LANGUAGE_MODEL].model
    for asset in select(PC, REGISTRY).assets:
        if asset is not language_model:
            put(asset, tmp_path)
    assert installed_ports(finder(tmp_path, PC), tmp_path).minutes is None

    put(language_model, tmp_path)
    assert isinstance(installed_ports(finder(tmp_path, PC), tmp_path).minutes, LlamaMinutesWriter)
