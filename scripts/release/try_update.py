"""Let an installed older app update itself to the new one, through the commands its page uses.

    python scripts/release/try_update.py <folder of build_app.py --older> <the new installer>

This computer plays the release page. The app asks for an update, downloads the new version,
checks its signature, installs it and starts again. Then the new version has to be in the place of
the old one and run with its backend, and the meetings have to be there still. For Windows and the
AppImage. It runs only on a hosted runner. Standard library, and Node for the page on Windows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from build_app import UPDATE_PORT
from try_app import (
    CHINESE,
    MOUNTED,
    PROGRAM,
    Failed,
    expect_none_left,
    install_windows,
    run,
    running_from,
    say,
    screen,
    wait_until,
)
from version import ROOT, check

DEBUGGING, DRIVER = 18098, 18097
Ask = Callable[[str], Any]
"""Runs a command of the shell from the page, and gives its answer."""


def patiently(ask: Callable[[], Any]) -> Any:
    """The window needs a while before it takes orders."""
    for _ in range(60):
        try:
            return ask()
        except (Failed, OSError, urllib.error.URLError):
            time.sleep(1)
    return ask()


def windows_page() -> Ask:
    script = Path(__file__).with_name("page.mjs")

    def ask(command: str) -> Any:
        call = f"window.__TAURI_INTERNALS__.invoke('{command}')"
        return json.loads(run(["node", script, str(DEBUGGING), call]))

    return ask


def webdriver(method: str, path: str, body: Any = None) -> Any:
    request = urllib.request.Request(
        f"http://127.0.0.1:{DRIVER}{path}",
        None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as answer:
            return json.load(answer)["value"]
    except urllib.error.HTTPError as error:
        raise Failed(f"WebKitWebDriver: {error.read().decode(errors='replace')}") from error


def linux_page(program: Path) -> Ask:
    """Starts the app too, since the driver of WebKit wants to do that itself."""
    options = {"binary": str(program), "args": list[str]()}
    wanted = {"capabilities": {"alwaysMatch": {"webkitgtk:browserOptions": options}}}
    session = webdriver("POST", "/session", wanted)["sessionId"]

    def ask(command: str) -> Any:
        script = (
            "const done = arguments[arguments.length - 1];"
            f"window.__TAURI_INTERNALS__.invoke('{command}')"
            ".then(done, (error) => done({failed: error}))"
        )
        return webdriver(
            "POST", f"/session/{session}/execute/async", {"script": script, "args": []}
        )

    return ask


def digest(path: Path) -> str:
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def version_of(program: Path) -> str:
    """Empty while the installer replaces the file."""
    asked = f"(Get-Item -LiteralPath '{program}').VersionInfo.ProductVersion"
    try:
        return run(["powershell", "-NoProfile", "-Command", asked]).strip()
    except Failed:
        return ""


def update(ask: Ask, version: str, places: tuple[Path, ...], is_new: Callable[[], bool]) -> None:
    offered = patiently(lambda: ask("update_check"))
    if offered.get("state") != "available" or offered.get("version") != version:
        raise Failed(f"the app answers {offered}")
    say(f"ok   the older app finds the update: {offered}")
    before = set(running_from(*places))
    try:
        said = ask("update_install")
    except (Failed, OSError) as error:
        said = f"no answer: {str(error)[:200]}"
    say(f"     the app says {said}")
    wait_until("the new version is in place", is_new, 180)

    def new_backend() -> bool:
        ours = running_from(*places)
        return any(Path(path).stem == "backend" for pid, path in ours.items() if pid not in before)

    wait_until("the new version has started by itself, with its backend", new_backend, 120)
    say("ok   the update was installed, and the new version runs with its backend")


def end(places: tuple[Path, ...]) -> None:
    for pid, path in running_from(*places).items():
        if Path(path).stem == PROGRAM:
            run(["taskkill", "/F", "/PID", str(pid)] if sys.platform == "win32"
                else ["kill", "-KILL", str(pid)])  # fmt: skip
    expect_none_left(*places)


def on_windows(older: Path, version: str, work: Path) -> None:
    app = install_windows(older, work)
    places = (app.resources,)
    meeting = Path(os.environ["LOCALAPPDATA"]) / PROGRAM / "kept.txt"
    meeting.parent.mkdir(parents=True, exist_ok=True)
    meeting.write_text("x")
    subprocess.Popen(
        [app.program],
        env={
            **os.environ,
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={DEBUGGING}",
        },
    )
    update(windows_page(), version, places, lambda: version_of(app.program) == version)
    if not meeting.is_file():
        raise Failed("the update deleted the data folder")
    say("ok   the data folder is as it was")
    end(places)


def on_linux(older: Path, new: Path, version: str, work: Path) -> None:
    program = work / CHINESE / "Meeting Minutes AI.AppImage"
    shutil.copyfile(older, program)
    program.chmod(0o755)
    os.environ["TAURI_WEBVIEW_AUTOMATION"] = "true"
    with screen():
        driver = subprocess.Popen(["WebKitWebDriver", f"--port={DRIVER}"])
        try:
            time.sleep(2)
            ask = linux_page(program)
            wanted = digest(new)
            update(ask, version, (MOUNTED,), lambda: digest(program) == wanted)
            end((MOUNTED,))
        finally:
            driver.kill()
            driver.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("older", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("this installs the app, so it runs only on a hosted runner")
    version = check(ROOT)
    [older] = args.older.resolve().glob("older.*")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        work = Path(folder).resolve()
        (work / CHINESE).mkdir()
        offers = work / "release page"
        offers.mkdir()
        shutil.copy(args.older / "latest.json", offers)
        new = Path(shutil.copy(args.new, offers))
        server = ThreadingHTTPServer(
            ("127.0.0.1", UPDATE_PORT), partial(SimpleHTTPRequestHandler, directory=str(offers))
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        os.environ["MMA_UPDATE_URL"] = f"http://127.0.0.1:{UPDATE_PORT}/latest.json"
        try:
            if sys.platform == "win32":
                on_windows(older, version, work)
            else:
                on_linux(older, new, version, work)
        except (Failed, OSError, subprocess.SubprocessError) as error:
            print(f"FAIL {error}", file=sys.stderr)
            return 1
        finally:
            server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
