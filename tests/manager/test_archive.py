from __future__ import annotations

import os
import tarfile
from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.manager.archive import unpack
from tests.manager.support import tar_entry, tar_of, zip_of

OUTSIDE = [
    "../evil",
    "bin/../../evil",
    "/abs/evil",
    "C:/evil",
    "C:evil",
    "..\\evil",
    "bin\\..\\..\\evil",
    "\\evil",
    ".. /evil",
    "bin/tool.exe:evil",
    "bin/..",
]


@pytest.fixture
def into(tmp_path: Path) -> Path:
    folder = tmp_path / "data" / "out"
    folder.mkdir(parents=True)
    return folder


def refused(tmp_path: Path, into: Path, archive: bytes) -> None:
    file = tmp_path / "archive"
    file.write_bytes(archive)
    with pytest.raises(AppError) as caught:
        unpack(file, into)
    assert caught.value.code == "archive_unsafe"
    assert list(into.iterdir()) == []
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["archive", "data", "out"]


@pytest.mark.parametrize("name", OUTSIDE)
def test_an_entry_outside_the_folder_stops_everything(
    tmp_path: Path, into: Path, name: str
) -> None:
    refused(tmp_path, into, zip_of({"fine": b"x", name: b"x"}))
    refused(tmp_path, into, tar_of(tar_entry("fine", b"x"), tar_entry(name, b"x")))


@pytest.mark.parametrize("link", ["/etc/passwd", "../out", "a/../../b", "C:\\x", "", "a\\b"])
def test_a_link_that_could_point_outside_is_refused(tmp_path: Path, into: Path, link: str) -> None:
    refused(tmp_path, into, tar_of(tar_entry("lib", kind=tarfile.SYMTYPE, link=link)))


def test_a_hard_link_outside_and_a_device_are_refused(tmp_path: Path, into: Path) -> None:
    refused(tmp_path, into, tar_of(tar_entry("copy", kind=tarfile.LNKTYPE, link="../secret")))
    refused(tmp_path, into, tar_of(tar_entry("device", kind=tarfile.CHRTYPE)))


def test_a_library_and_its_links_are_unpacked_as_the_mac_and_linux_builds_have_them(
    tmp_path: Path, into: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "archive"
    file.write_bytes(
        tar_of(
            tar_entry("./", kind=tarfile.DIRTYPE, mode=0o755),
            tar_entry("./llama/libllama.0.dylib", b"lib"),
            tar_entry("./llama/libllama.dylib", kind=tarfile.SYMTYPE, link="libllama.0.dylib"),
            tar_entry("./llama/copy", kind=tarfile.LNKTYPE, link="llama/libllama.0.dylib"),
        )
    )
    made: list[tuple[str, Path]] = []
    try:
        os.symlink("nothing", tmp_path / "probe")
    except OSError:
        # Windows lets few accounts make a symlink, so only the request for it is recorded.
        def record(link: str, place: Path) -> None:
            made.append((link, place))

        monkeypatch.setattr(os, "symlink", record)

    unpack(file, into)

    assert (into / "llama/copy").read_bytes() == b"lib"
    if made:
        assert made == [("libllama.0.dylib", into.resolve() / "llama/libllama.dylib")]
    else:
        assert (into / "llama/libllama.dylib").read_bytes() == b"lib"


def test_programs_keep_their_execute_bit_and_nothing_more(
    tmp_path: Path, into: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "archive"
    file.write_bytes(
        tar_of(
            tar_entry("tool", b"x", mode=0o755),
            tar_entry("root", b"x", mode=0o4777),
            tar_entry("data", b"x", mode=0o444),
            tar_entry("closed", kind=tarfile.DIRTYPE, mode=0o000),
        )
    )
    asked: dict[str, int] = {}

    def chmod(path: Path, mode: int) -> None:
        asked[path.name] = mode

    # Windows has no execute bit to read back, so the request for it is recorded.
    monkeypatch.setattr(Path, "chmod", chmod)

    unpack(file, into)

    assert asked == {"tool": 0o755, "root": 0o755, "data": 0o644, "closed": 0o700}


def test_a_damaged_archive_is_said_to_be_damaged(tmp_path: Path, into: Path) -> None:
    whole = tar_of(tar_entry("big", os.urandom(200_000)))
    for data in (b"not an archive", whole[:5_000]):
        file = tmp_path / "archive"
        file.write_bytes(data)
        with pytest.raises(AppError) as caught:
            unpack(file, into)
        assert caught.value.code == "archive_damaged"
