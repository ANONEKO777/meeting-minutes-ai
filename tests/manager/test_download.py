from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.errors import AppError
from backend.manager.download import Cancelled, Phase, Progress, install
from backend.manager.folders import Folders, fetched_bytes, find
from backend.manager.registry import Asset
from tests.manager.support import (
    QUICK,
    Server,
    blob,
    model,
    runtime,
    serve,
    tar_entry,
    tar_of,
    zip_of,
)

SIZE = 3_000_000
DATA = blob(SIZE)


@pytest.fixture
def server() -> Generator[Server]:
    with serve() as running:
        yield running


@pytest.fixture
def folders(tmp_path: Path) -> Folders:
    return Folders(tmp_path / "data")


def get(
    folders: Folders,
    *assets: Asset,
    report: Callable[[Progress], None] = lambda _: None,
    cancel: threading.Event | None = None,
) -> None:
    install(assets, folders, report, cancel or threading.Event(), QUICK)


def refused(folders: Folders, *assets: Asset) -> str:
    with pytest.raises(AppError) as caught:
        get(folders, *assets)
    return caught.value.code


def everything_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir())


def test_a_model_of_two_files_is_found_only_when_both_are_there(
    server: Server, folders: Folders
) -> None:
    pair = model("pair", server.file("one.onnx", DATA), server.file("two.onnx", blob(1000, 2)))
    assert find(pair, folders) is None

    get(folders, pair)

    home = find(pair, folders)
    assert home is not None
    assert (home / "one.onnx").read_bytes() == DATA
    assert everything_in(folders.data) == ["models/pair/one.onnx", "models/pair/two.onnx"]

    (home / "two.onnx").unlink()
    assert find(pair, folders) is None
    server.ranges.clear()
    get(folders, pair)
    assert find(pair, folders) == home
    assert server.ranges == [("two.onnx", None)]


def test_a_cut_connection_goes_on_from_the_bytes_on_disk(server: Server, folders: Folders) -> None:
    server.cuts = [1_200_000]
    asset = model("m", server.file("m.bin", DATA))

    get(folders, asset)

    assert (folders.data / "models/m/m.bin").read_bytes() == DATA
    assert server.ranges == [("m.bin", None), ("m.bin", "bytes=1200000-")]


def test_a_server_without_ranges_sends_the_whole_file_again(
    server: Server, folders: Folders
) -> None:
    server.cuts, server.ignores_ranges = [1_200_000], True

    get(folders, model("m", server.file("m.bin", DATA)))

    assert (folders.data / "models/m/m.bin").read_bytes() == DATA


def test_a_busy_server_is_asked_again(server: Server, folders: Folders) -> None:
    server.refusals = [503, 429]
    asset = model("m", server.file("m.bin", DATA))
    phases: list[Phase] = []

    get(folders, asset, report=lambda p: phases.append(p.phase))

    assert find(asset, folders)
    assert phases.count(Phase.WAITING) == 2


def test_an_outage_ends_the_download_and_keeps_what_was_fetched(
    server: Server, folders: Folders
) -> None:
    asset = model("m", server.file("m.bin", DATA))
    server.cuts = [1_000_000, 0, 0, 0]

    assert refused(folders, asset) == "download_interrupted"

    assert find(asset, folders) is None
    assert fetched_bytes(asset, folders) == 1_000_000


def test_a_missing_file_is_not_asked_for_twice(server: Server, folders: Folders) -> None:
    asset = model("m", server.file("m.bin", DATA))
    server.files.clear()

    assert refused(folders, asset) == "download_refused"
    assert len(server.ranges) == 1


def test_a_file_with_another_hash_is_never_installed_and_not_kept(
    server: Server, folders: Folders
) -> None:
    asset = model("m", server.file("m.bin", DATA, sha256="0" * 64))

    assert refused(folders, asset) == "download_damaged"

    assert find(asset, folders) is None
    assert everything_in(folders.data) == []


def test_a_damaged_part_from_an_earlier_run_is_caught_and_the_next_try_works(
    server: Server, folders: Folders
) -> None:
    asset = model("m", server.file("m.bin", DATA))
    part = folders.data / "downloads/m/m.bin.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(bytes(1_000_000))

    assert refused(folders, asset) == "download_damaged"
    get(folders, asset)

    assert (folders.data / "models/m/m.bin").read_bytes() == DATA


def test_a_file_of_another_size_is_refused_before_it_is_fetched(
    server: Server, folders: Folders
) -> None:
    asset = model("m", server.file("m.bin", DATA))
    server.files["m.bin"] = DATA + b"more"

    assert refused(folders, asset) == "download_changed"
    assert fetched_bytes(asset, folders) == 0


def disk_with(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    def usage(_: Path) -> SimpleNamespace:
        return SimpleNamespace(free=free)

    monkeypatch.setattr(shutil, "disk_usage", usage)


def test_too_little_space_for_the_archive_and_its_contents_is_said_before_any_request(
    server: Server, folders: Folders, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = server.file("p.zip", zip_of({"p.exe": b"MZ"}), unpacked=5_000_000)
    asset = runtime("p", archive, paths=("p.exe",))
    needed = archive.size_bytes + 5_000_000

    disk_with(monkeypatch, needed - 1)
    assert refused(folders, asset) == "disk_full"
    assert server.ranges == []

    disk_with(monkeypatch, needed)
    get(folders, asset)
    assert find(asset, folders)


def test_space_is_not_asked_for_bytes_that_are_already_here(
    server: Server, folders: Folders, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = model("m", server.file("m.bin", DATA))
    part = folders.data / "downloads/m/m.bin.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(DATA[:2_000_000])
    disk_with(monkeypatch, SIZE - 2_000_000)

    get(folders, asset)

    assert find(asset, folders)
    assert server.ranges == [("m.bin", "bytes=2000000-")]


def test_a_cancel_stops_soon_and_the_next_run_goes_on(server: Server, folders: Folders) -> None:
    server.pause_s = 0.05
    asset = model("m", server.file("m.bin", DATA))
    cancel = threading.Event()

    def stop_at_a_third(progress: Progress) -> None:
        if progress.overall > 0.33:
            cancel.set()

    with pytest.raises(Cancelled):
        get(folders, asset, report=stop_at_a_third, cancel=cancel)

    kept = fetched_bytes(asset, folders)
    assert SIZE / 3 <= kept < SIZE
    assert find(asset, folders) is None

    server.pause_s = 0
    get(folders, asset)
    assert (folders.data / "models/m/m.bin").read_bytes() == DATA
    assert server.ranges[-1] == ("m.bin", f"bytes={kept}-")


KILLED = """
import json, sys, threading
from pathlib import Path
from backend.manager.download import install
from backend.manager.folders import Folders
from backend.manager.registry import Model
asset = Model.model_validate_json(sys.argv[1])
tell = lambda progress: print(progress.overall, flush=True)
install([asset], Folders(Path(sys.argv[2])), tell, threading.Event())
"""


def test_a_download_whose_process_is_killed_goes_on_in_the_next_one(
    server: Server, folders: Folders
) -> None:
    server.pause_s = 0.05
    asset = model("m", server.file("m.bin", DATA))
    command = [sys.executable, "-c", KILLED, asset.model_dump_json(), str(folders.data)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as running:
        assert running.stdout is not None
        for line in running.stdout:
            if float(line) > 0.33:
                break
        running.kill()

    assert find(asset, folders) is None
    kept = fetched_bytes(asset, folders)
    assert 0 < kept < SIZE

    server.pause_s = 0
    get(folders, asset)
    assert (folders.data / "models/m/m.bin").read_bytes() == DATA
    assert server.ranges == [("m.bin", None), ("m.bin", f"bytes={kept}-")]


def program(server: Server, contents: bytes) -> Asset:
    return runtime(
        "tool",
        server.file("tool.zip", contents, unpacked=100),
        paths=("bin/tool.exe", "bin/tool.dll"),
    )


def test_a_program_is_unpacked_and_its_archive_removed(server: Server, folders: Folders) -> None:
    asset = program(server, zip_of({"bin/tool.exe": b"MZ", "bin/tool.dll": b"dll"}))

    get(folders, asset)

    assert find(asset, folders) == folders.data / "runtimes/tool"
    assert everything_in(folders.data) == [
        "runtimes/tool/bin/tool.dll",
        "runtimes/tool/bin/tool.exe",
    ]


def test_an_unpacking_that_was_killed_starts_again_without_a_download(
    server: Server, folders: Folders
) -> None:
    contents = zip_of({"bin/tool.exe": b"MZ", "bin/tool.dll": b"dll"})
    asset = program(server, contents)
    for path, data in {
        "downloads/tool/tool.zip": contents,
        "runtimes/tool.unpacking/bin/tool.exe": b"M",
        "runtimes/tool.unpacking/stale": b"",
        "runtimes/tool/bin/tool.exe": b"half of an older install",
    }.items():
        (folders.data / path).parent.mkdir(parents=True, exist_ok=True)
        (folders.data / path).write_bytes(data)
    assert find(asset, folders) is None

    get(folders, asset)

    assert (folders.data / "runtimes/tool/bin/tool.exe").read_bytes() == b"MZ"
    assert len(everything_in(folders.data)) == 2
    assert server.ranges == []


def test_a_program_whose_archive_lacks_a_file_is_not_installed(
    server: Server, folders: Folders
) -> None:
    asset = program(server, zip_of({"bin/tool.exe": b"MZ"}))

    assert refused(folders, asset) == "archive_incomplete"
    assert find(asset, folders) is None
    assert not (folders.data / "runtimes/tool.unpacking").exists()


@pytest.mark.parametrize("compression", ["gz", "bz2", "xz"])
def test_each_tar_compression_unpacks(server: Server, folders: Folders, compression: str) -> None:
    data = tar_of(tar_entry("t/tool", b"ELF", mode=0o755), compression=compression)
    asset = runtime("tool", server.file("t.tar", data, unpacked=100), paths=("t/tool",))

    get(folders, asset)

    assert (folders.data / "runtimes/tool/t/tool").read_bytes() == b"ELF"


def test_a_program_that_ships_in_the_app_is_not_downloadable(folders: Folders) -> None:
    assert refused(folders, runtime("inside", paths=("tool",))) == "not_downloadable"


def test_the_progress_of_several_assets_rises_to_one(server: Server, folders: Folders) -> None:
    seen: list[Progress] = []
    assets = [model("a", server.file("a", DATA)), model("b", server.file("b", blob(1_000_000, 2)))]

    get(folders, *assets, report=seen.append)

    overall = [p.overall for p in seen]
    assert overall == sorted(overall)
    assert overall[-1] == 1.0
    at_the_end_of_a = max(p.overall for p in seen if p.asset.id == "a")
    assert at_the_end_of_a == pytest.approx(0.75)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to move an open file")
def test_a_virus_scanner_that_reads_the_new_files_is_waited_for(
    server: Server, folders: Folders
) -> None:
    asset = program(server, zip_of({"bin/tool.exe": b"MZ", "bin/tool.dll": b"dll"}))
    held = folders.data / "runtimes/tool.unpacking/bin/tool.exe"
    done = threading.Event()

    def scan() -> None:
        while not done.is_set():
            try:
                with held.open("rb"):
                    time.sleep(0.4)
                    return
            except OSError:
                time.sleep(0.0005)

    scanner = threading.Thread(target=scan)
    scanner.start()
    try:
        get(folders, asset)
    finally:
        done.set()
        scanner.join()
    assert find(asset, folders)
