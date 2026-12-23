"""Pack the Mac app into a disk image whose window shows where to drag it.

    uv run --no-project --with-requirements installer/mac/disk-image.txt \\
        python scripts/mac/disk_image.py <the .app> <the .dmg to write>

Tauri's own step lays the window out by driving Finder, and leaves that out on a build server. This
writes Finder's settings file (.DS_Store) itself, so every build gets the same window.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
VOLUME_ICON = ROOT / "app" / "src-tauri" / "icons" / "icon.icns"

# The centre of each icon, in points from the top left of the window's content.
APP_AT, APPLICATIONS_AT = (180, 170), (480, 170)
HIDDEN_BARS = ("ShowStatusBar", "ShowToolbar", "ShowTabView", "ShowPathbar", "ShowSidebar")
ATTEMPTS = 4


def write_layout(out: Path, app: str) -> None:
    from ds_store import DSStore  # pyright: ignore

    window: dict[str, Any] = dict.fromkeys(HIDDEN_BARS, False)
    window.update(WindowBounds="{{200, 200}, {660, 400}}", ContainerShowSidebar=False)
    window.update(PreviewPaneVisibility=False, SidebarWidth=0)
    view = {
        "viewOptionsVersion": 1,
        "arrangeBy": "none",
        "iconSize": 128.0,
        "textSize": 16.0,
        "labelOnBottom": True,
        "showIconPreview": True,
        "showItemInfo": False,
        "gridOffsetX": 0.0,
        "gridOffsetY": 0.0,
        "gridSpacing": 100.0,
        "scrollPositionX": 0.0,
        "scrollPositionY": 0.0,
        # 0 is Finder's own background, which follows light and dark mode.
        "backgroundType": 0,
        "backgroundColorRed": 1.0,
        "backgroundColorGreen": 1.0,
        "backgroundColorBlue": 1.0,
    }
    with DSStore.open(str(out), "w+") as store:  # pyright: ignore
        store["."]["vSrn"] = ("long", 1)
        store["."]["bwsp"] = window
        store["."]["icvp"] = view
        store["."]["icvl"] = (b"type", b"icnv")
        store[app]["Iloc"] = APP_AT
        store["Applications"]["Iloc"] = APPLICATIONS_AT


def hdiutil(*arguments: str | Path) -> str:
    """A hosted Mac now and then refuses a call while another program still reads the files."""
    for attempt in range(1, ATTEMPTS + 1):
        done = subprocess.run(
            ["hdiutil", *arguments], capture_output=True, encoding="utf-8", errors="replace"
        )
        if done.returncode == 0:
            return done.stdout
        said = (done.stderr or done.stdout).strip()
        print(f"hdiutil {arguments[0]}, attempt {attempt}: {said}", file=sys.stderr, flush=True)
        if "Resource busy" not in said or attempt == ATTEMPTS:
            raise RuntimeError(f"hdiutil {arguments[0]} ended with {done.returncode}: {said}")
        time.sleep(10 * attempt)
    raise AssertionError("the last attempt returns or raises")


@contextmanager
def mounted(image: Path, volume: Path) -> Generator[str]:
    """Yields the disk. Detaching goes by the disk and not by the folder: a refused detach may have
    unmounted the folder already, and then only the disk is left for the next attempt."""
    said = hdiutil("attach", "-nobrowse", "-noautoopen", "-mountpoint", volume, image)
    match = re.search(r"/dev/disk\d+", said)
    if match is None:
        raise RuntimeError(f"hdiutil attach named no disk: {said}")
    try:
        yield match[0]
    finally:
        hdiutil("detach", match[0])


def build(app: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        work = Path(folder)
        stage, writable, volume = work / "stage", work / "writable.dmg", work / "volume"
        stage.mkdir()
        volume.mkdir()
        # ditto keeps the signature, the modes and the links inside the app as they are.
        subprocess.run(["ditto", app, stage / app.name], check=True)
        (stage / "Applications").symlink_to("/Applications")
        write_layout(stage / ".DS_Store", app.name)
        shutil.copyfile(VOLUME_ICON, stage / ".VolumeIcon.icns")
        hdiutil("create", "-ov", "-srcfolder", stage, "-volname", app.stem,
                "-fs", "HFS+", "-format", "UDRW", writable)  # fmt: skip
        with mounted(writable, volume):
            # Makes Finder use .VolumeIcon.icns. `create` does not take this flag from the folder.
            subprocess.run(["SetFile", "-a", "C", volume], check=True)
            shutil.rmtree(volume / ".fseventsd", ignore_errors=True)
        hdiutil("convert", writable, "-format", "UDZO", "-imagekey", "zlib-level=9", "-ov",
                "-o", out)  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("app", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    build(args.app.resolve(), args.out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
