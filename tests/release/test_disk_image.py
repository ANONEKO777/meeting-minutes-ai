"""Mounting and letting go of a disk image, on a real Mac."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

from scripts.mac.disk_image import hdiutil, mounted


@pytest.mark.skipif(sys.platform != "darwin", reason="hdiutil is a program of macOS")
def test_a_disk_that_is_still_read_is_let_go_at_the_next_attempt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    image, volume = tmp_path / "small.dmg", tmp_path / "volume"
    volume.mkdir()
    hdiutil("create", "-size", "5m", "-fs", "HFS+", "-volname", "small", image)

    with mounted(image, volume) as disk:
        # A reader of the raw disk lets the folder be unmounted but not the disk be ejected.
        reader = open(disk.replace("/dev/disk", "/dev/rdisk"), "rb", buffering=0)  # noqa: SIM115
        threading.Timer(5, reader.close).start()

    assert "Resource busy" in capsys.readouterr().err
    assert not os.path.ismount(volume)
    assert not Path(disk).exists()
