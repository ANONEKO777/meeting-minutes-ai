from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.engines.crispasr import CrispAsr
from backend.engines.installed import installed_ports
from backend.engines.whispercpp import WhisperCpp
from backend.manager.folders import Folders
from backend.manager.hardware import Hardware
from backend.manager.profiles import Role, select
from backend.manager.resolve import Engine, resolve
from tests.manager.test_resolve import NO_CARD, PC, REGISTRY, put


def finder(root: Path, hardware: Hardware) -> Callable[[Role], Engine]:
    return lambda role: resolve(role, Folders(root), hardware=hardware, registry=REGISTRY)


@pytest.mark.parametrize(("hardware", "recognizer"), [(PC, CrispAsr), (NO_CARD, WhisperCpp)])
def test_a_run_uses_the_recogniser_that_suits_the_computer(
    tmp_path: Path, hardware: Hardware, recognizer: type
) -> None:
    for asset in select(hardware, REGISTRY).assets:
        put(asset, tmp_path)

    assert isinstance(installed_ports(finder(tmp_path, hardware)).recognizer, recognizer)


def test_a_run_without_its_models_says_which_to_download(tmp_path: Path) -> None:
    with pytest.raises(AppError) as missing:
        installed_ports(finder(tmp_path, PC))
    assert (missing.value.code, "Silero VAD" in missing.value.message) == ("engine_missing", True)
