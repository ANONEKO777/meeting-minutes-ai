"""Give `tauri build` the programs that pack an AppImage, so that it downloads none.

The bundler fetches linuxdeploy and its helpers when they are missing, some of them from addresses
whose file can change, and one of them starts every AppImage. installer/linux/bundler-tools.json
has a release and a SHA-256 for each. build_app.py puts them where the bundler looks first, and
afterwards searches its output for a download. Written for tauri-cli 2.13.1: when a newer one looks
in other places, the build fails with the address it wanted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from build_tools import ROOT, BuildError, download

PINS = ROOT / "installer" / "linux" / "bundler-tools.json"
RUNTIME = "runtime-x86_64"
"""What an AppImage starts with. appimagetool takes the file LDAI_RUNTIME_FILE names."""


def seed(cache: Path) -> dict[str, str]:
    """Fills `cache`, and gives the variables that make the bundler use it."""
    tools = cache / "tauri"
    for name, pin in json.loads(PINS.read_text(encoding="utf-8")).items():
        download(pin["url"], pin["sha256"], tools / name).chmod(0o755)
    return {
        "XDG_CACHE_HOME": str(cache),
        "LDAI_RUNTIME_FILE": str(tools / RUNTIME),
        # linuxdeploy is an AppImage itself. This runs it without FUSE.
        "APPIMAGE_EXTRACT_AND_RUN": "1",
        # strip would cut off the archive that PyInstaller puts behind a program.
        "NO_STRIP": "true",
    }


def expect_no_download(output: str) -> None:
    if found := re.findall(r"^.*Downloading .*https?://.*$", output, re.MULTILINE):
        raise BuildError("the bundler fetched something that is not pinned:\n" + "\n".join(found))
