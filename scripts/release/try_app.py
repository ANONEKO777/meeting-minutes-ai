"""Use the app the way a person's computer would, on a computer that never built it.

    python scripts/release/try_app.py resources <the app's resource folder> [--clip <file>]
    python scripts/release/try_app.py install <setup.exe, .dmg, .AppImage or .deb> [--clip <file>]
        [--pictures <folder>]

`resources` starts the backend of an app that is already unpacked, as the shell starts it, and
talks to it. With `--clip`, a recording of somebody speaking, it also downloads the models this
computer needs, turns the clip into a transcript and exports that as a Word file.

`install` does this with the app it installs, in a folder with a Chinese name where the installer
lets a person choose one. It then starts the app itself, looks for its backend, ends the app the
hard way and looks for programs that stayed. Last it removes the app and looks for the meetings,
which have to stay. It runs only on a hosted runner, because it installs and removes the app.
Standard library only.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from version import ROOT, check

PRODUCT = json.loads((ROOT / "app/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))[
    "productName"
]
PROGRAM = "meeting-minutes-ai"
CHINESE = "會議 測試"
MODEL = "whisper-large-v3-turbo"
MOUNTED = Path(tempfile.gettempdir()) / ".mount_"
"""Where a running AppImage is mounted, up to a random end."""


class Failed(Exception):
    pass


def say(text: str) -> None:
    print(text, flush=True)


def run(command: Sequence[str | Path] | str, timeout: float = 600) -> str:
    try:
        done = subprocess.run(
            command if isinstance(command, str) else [str(part) for part in command],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as late:
        # Here the output is bytes on Linux and macOS, whatever the encoding above says.
        parts: list[bytes | str] = [part for part in (late.stdout, late.stderr) if part]
        said = "".join(p.decode("utf-8", "replace") if isinstance(p, bytes) else p for p in parts)
        raise Failed(f"{command} was still running after {timeout:.0f} s: {said[-3000:]}") from late
    if done.returncode != 0:
        said = (done.stdout + done.stderr)[-3000:]
        raise Failed(f"{command} ended with {done.returncode}: {said}")
    return done.stdout


def wait_until(what: str, true: Callable[[], bool], seconds: float) -> None:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise Failed(f"waited {seconds:.0f} s for this: {what}")
        time.sleep(1)


def programs() -> dict[int, str]:
    """Every process, with the full path of its program where the system tells it."""
    found: dict[int, str] = {}
    if sys.platform == "win32":
        listed = run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
                "Get-CimInstance Win32_Process | Where-Object ExecutablePath |"
                ' ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath)" }',
            ]
        )
    elif sys.platform == "darwin":
        listed = run(["ps", "-axww", "-o", "pid=,comm="])
    else:
        for process in Path("/proc").glob("[0-9]*"):
            try:
                found[int(process.name)] = os.readlink(process / "exe")
            except OSError:
                continue
        return found
    for line in listed.splitlines():
        pid, _, path = line.strip().partition(" ")
        found[int(pid)] = path.strip()
    return found


def running_from(*places: Path) -> dict[int, str]:
    starts = tuple(str(place) for place in places)
    return {pid: path for pid, path in programs().items() if path.startswith(starts)}


def expect_none_left(*places: Path) -> None:
    left: dict[int, str] = {}

    def gone() -> bool:
        nonlocal left
        left = running_from(*places)
        return not left

    try:
        wait_until("the app's programs have ended", gone, 20)
    except Failed as error:
        raise Failed(f"{error}. These still run: {left}") from error
    say("ok   no program of the app is left")


# ---- the backend ---------------------------------------------------------------------------------


class Api:
    def __init__(self, port: str, token: str) -> None:
        self.base, self.token = f"http://127.0.0.1:{port}", token
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def raw(self, method: str, path: str, body: object = None, *, token: bool = True) -> bytes:
        headers = {"content-type": "application/json"}
        if token:
            headers["authorization"] = f"Bearer {self.token}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with self.open(request, timeout=120) as reply:
                return reply.read()
        except urllib.error.HTTPError as error:
            said = error.read().decode(errors="replace")
            raise Failed(f"{method} {path} answered {error.code}: {said}") from error

    def ask(self, method: str, path: str, body: object = None) -> Any:
        return json.loads(self.raw(method, path, body))


@contextmanager
def backend(resources: Path, data: Path) -> Generator[Api]:
    """The packed backend, started as app/src-tauri/src/sidecar.rs does, and with the short PATH
    that a program started from the desktop has. A runner's own has an FFmpeg and a Python."""
    program = resources / "backend" / ("backend.exe" if sys.platform == "win32" else "backend")
    system = os.environ.get("SYSTEMROOT", "")
    env = {
        **{name: value for name, value in os.environ.items() if not name.startswith("PYTHON")},
        "PATH": rf"{system}\System32;{system}" if system else "/usr/bin:/bin:/usr/sbin:/sbin",
        "MMA_BUNDLE_DIR": str(resources),
        "MMA_FFMPEG_DIR": str(resources / "ffmpeg"),
        "MMA_USER_DATA": str(data),
        "PYTHONUTF8": "1",
    }
    data.mkdir(parents=True, exist_ok=True)
    with (data / "stderr.txt").open("w+", encoding="utf-8", errors="replace") as errors:
        started = time.monotonic()
        process = subprocess.Popen(
            [str(program)],
            cwd=resources,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
            encoding="utf-8",
        )
        too_long = threading.Timer(120, process.kill)
        too_long.start()
        try:
            assert process.stdout is not None
            line = process.stdout.readline()
            too_long.cancel()
            ready = re.fullmatch(r"READY port=(\d+) token=(\S+)\s*", line)
            if ready is None:
                process.kill()
                process.wait()
                errors.seek(0)
                raise Failed(f"no READY line but {line!r}. It said: {errors.read()[-3000:]}")
            say(f"ok   READY after {time.monotonic() - started:.1f} s, from {resources}")
            yield Api(ready[1], ready[2])
        finally:
            too_long.cancel()
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                raise Failed("the backend did not end within 30 s of being asked") from None
            finally:
                errors.seek(0)
                if said := errors.read().strip():
                    say(f"     the backend wrote: {said[-1500:]}")


def talk(api: Api, version: str) -> None:
    try:
        api.raw("GET", "/api/health", token=False)
    except Failed as error:
        if " answered 401" not in str(error):
            raise
    else:
        raise Failed("the backend answers somebody without the token")
    health = api.ask("GET", "/api/health")
    if health != {"ok": True, "version": version}:
        raise Failed(f"/api/health says {health}, and this is {version}")
    say(f"ok   /api/health says {health}, and refuses a request without the token")

    setup = api.ask("GET", "/api/setup")
    say(f"     hardware {setup['hardware']}")
    say(f"     profile {setup['profile']['id']}: {setup['profile']['reason']}")
    for asset in setup["models"]:
        say(f"     {asset['state']:9} {asset['id']}")
    inside = [asset for asset in setup["models"] if not asset["sources"]]
    if missing := [asset["id"] for asset in inside if asset["state"] != "installed"]:
        raise Failed(f"the app does not find programs it carries: {missing}")
    if not inside and sys.platform != "win32":
        raise Failed("no program of this profile comes with the app")
    say(f"ok   /api/setup finds the programs inside the app: {[a['id'] for a in inside]}")


def refuse_captions(api: Api) -> None:
    """Before any model is there. Only packed captions answer so. Without them it is a 404."""
    meeting = api.ask("POST", "/api/meetings/record", {"title": "即時字幕試用"})["meeting"]
    at = f"/api/live/{meeting['id']}/start"
    try:
        api.raw("POST", at)
    except Failed as error:
        said = str(error)
    else:
        raise Failed("captions started without a model")
    if '"live_unavailable"' not in said and '"engine_missing"' not in said:
        raise Failed(said)
    say(f"ok   {said}")
    api.raw("DELETE", f"/api/meetings/{meeting['id']}")


def transcribe(api: Api, clip: Path) -> None:
    """A run over `clip` with one speaker, which needs the recogniser and the voice detector."""
    models = {asset["id"]: asset for asset in api.ask("GET", "/api/setup")["models"]}
    wanted = [id for id in models if id == MODEL or id.startswith(("silero-vad", "whispercpp"))]
    missing = [id for id in wanted if models[id]["state"] != "installed"]
    started = time.monotonic()
    api.ask("POST", "/api/setup/downloads", {"ids": missing})
    wait_until(
        "the downloads end", lambda: api.ask("GET", "/api/setup")["active_download"] is None, 900
    )
    models = {asset["id"]: asset for asset in api.ask("GET", "/api/setup")["models"]}
    if missing := [id for id in wanted if models[id]["state"] != "installed"]:
        raise Failed(f"these were not installed: {missing}")
    say(f"ok   downloaded what {wanted} still needed in {time.monotonic() - started:.0f} s")

    started = time.monotonic()
    meeting = api.ask(
        "POST",
        "/api/meetings/import",
        {"path": str(clip), "title": "安裝檔試用", "speaker_count": 1},
    )
    at = f"/api/meetings/{meeting['id']}"
    api.ask("POST", f"{at}/process", {})
    wait_until("the run ends", lambda: api.ask("GET", at)["active_job"] is None, 900)
    detail = api.ask("GET", at)
    if detail["meeting"]["state"] != "done":
        raise Failed(f"the run ended so: {detail['meeting']}")
    texts = [utterance["text"] for utterance in detail["transcript"]["utterances"]]
    if not any(text.strip() for text in texts):
        raise Failed("the transcript is empty")
    say(f"ok   {clip.name} became {texts} in {time.monotonic() - started:.0f} s")

    word = zipfile.ZipFile(io.BytesIO(api.raw("GET", f"{at}/export?format=docx")))
    document = word.read("word/document.xml").decode("utf-8")
    if "安裝檔試用" not in document:
        raise Failed("the Word file does not name the meeting")
    say("ok   the transcript was exported as a Word file")


def try_backend(resources: Path, work: Path, clip: Path | None) -> None:
    with backend(resources, work / "資料") as api:
        talk(api, check(ROOT))
        refuse_captions(api)
        if clip is not None:
            # A copy, so that the path has Chinese characters and a space in it too.
            spoken = work / f"{CHINESE}{clip.suffix}"
            shutil.copyfile(clip, spoken)
            transcribe(api, spoken)
    expect_none_left(resources)


# ---- the installed app ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Installed:
    program: Path
    resources: Path
    remove: Callable[[], None]


def install_windows(setup: Path, work: Path) -> Installed:
    place = work / CHINESE / "App"
    # NSIS takes everything after /D= as the folder, with no quotation marks around it.
    run(f'"{setup}" /S /D={place}')

    def remove() -> None:
        """The uninstaller goes on in a copy of itself, so its first process ends at once."""
        data = Path(os.environ["LOCALAPPDATA"]) / PROGRAM
        elsewhere = work / "elsewhere"
        for file in (data / "meetings" / "one" / "meeting.json", elsewhere / "model.bin"):
            file.parent.mkdir(parents=True)
            file.write_text("{}")
        run(["cmd", "/c", "mklink", "/J", str(data / "models"), str(elsewhere)])

        def uninstall(*options: str) -> None:
            run([place / "uninstall.exe", "/S", *options])
            wait_until("the program folder is gone", lambda: not place.exists(), 60)

        uninstall()
        if not (data / "meetings" / "one" / "meeting.json").is_file():
            raise Failed("removing the app deleted the meetings")
        say("ok   removing the app keeps the meetings")

        run(f'"{setup}" /S /D={place}')
        uninstall("/DELETEAPPDATA")
        wait_until("the data folder is gone", lambda: not data.exists(), 60)
        if not (elsewhere / "model.bin").is_file():
            raise Failed("deleting the data also emptied a folder that was only linked into it")
        say("ok   removing the app with its data stops at a link to another folder")

    return Installed(place / f"{PROGRAM}.exe", place, remove)


def install_mac(image: Path, work: Path) -> Installed:
    mount, place = work / "mount", work / CHINESE / f"{PRODUCT}.app"
    mount.mkdir()
    run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", mount, image])
    try:
        shown = sorted(path.name for path in mount.iterdir() if not path.name.startswith("."))
        if shown != ["Applications", f"{PRODUCT}.app"]:
            raise Failed(f"the disk image shows {shown}")
        run(["ditto", mount / f"{PRODUCT}.app", place])
    finally:
        run(["hdiutil", "detach", "-force", mount])
    run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", place])
    say("ok   the disk image holds the app and the Applications link, and the signature is whole")
    contents = place / "Contents"
    return Installed(
        contents / "MacOS" / PROGRAM, contents / "Resources", lambda: shutil.rmtree(place)
    )


def install_appimage(image: Path, work: Path) -> Installed:
    """The backend is tried from an unpacked copy, whose folder can have a Chinese name, and the
    app from the file a person downloads."""
    place = work / CHINESE
    program = place / image.name
    shutil.copyfile(image, program)
    program.chmod(0o755)
    subprocess.run([str(program), "--appimage-extract"], cwd=place, check=True, stdout=-3)
    return Installed(
        program, place / "squashfs-root" / "usr" / "lib" / PRODUCT, lambda: shutil.rmtree(place)
    )


def install_deb(package: Path, work: Path) -> Installed:
    say(run(["dpkg-deb", "--info", package]))
    run(["sudo", "apt-get", "update", "-q"])
    run(["sudo", "apt-get", "install", "-y", "-q", package.resolve()])
    name = run(["dpkg-deb", "--field", package, "Package"]).strip()
    resources = Path("/usr/lib") / PRODUCT

    def remove() -> None:
        run(["sudo", "apt-get", "remove", "-y", "-q", name])
        if resources.exists():
            raise Failed(f"{resources} is still there after the package was removed")

    return Installed(Path("/usr/bin") / PROGRAM, resources, remove)


INSTALLERS = {
    ".exe": install_windows,
    ".dmg": install_mac,
    ".AppImage": install_appimage,
    ".deb": install_deb,
}


@contextmanager
def screen() -> Generator[None]:
    """On Linux a screen that nobody sees. The session bus comes from dbus-run-session."""
    if sys.platform != "linux":
        yield
        return
    os.environ["DISPLAY"] = ":99"
    server = subprocess.Popen(["Xvfb", ":99", "-screen", "0", "1366x900x24"])
    try:
        time.sleep(2)
        yield
    finally:
        server.terminate()
        server.wait()


def photograph(picture: Path) -> None:
    """For a person to look at. Nothing depends on it."""
    commands = {
        "linux": ["import", "-window", "root", str(picture)],
        "darwin": ["screencapture", "-x", str(picture)],
        "win32": [
            "powershell",
            "-NoProfile",
            "-Command",
            "Add-Type -AssemblyName System.Windows.Forms, System.Drawing;"
            "$all = [Windows.Forms.SystemInformation]::VirtualScreen;"
            "$held = New-Object Drawing.Bitmap $all.Width, $all.Height;"
            "[Drawing.Graphics]::FromImage($held).CopyFromScreen($all.Location, [Drawing.Point]::Empty, $all.Size);"  # noqa: E501
            f"$held.Save('{picture}')",
        ],
    }
    try:
        run(commands[sys.platform], timeout=60)
    except (Failed, OSError, subprocess.TimeoutExpired) as error:
        say(f"     no picture: {error}")


def try_window(app: Installed, work: Path, picture: Path | None) -> None:
    """The app starts its backend, both keep running, and the backend goes with the app when that
    is killed."""
    places = (app.program, app.resources, MOUNTED)
    data = work / "視窗資料"
    log = work / "app.log"
    with log.open("wb") as said, screen():
        env = {**os.environ, "MMA_USER_DATA": str(data)}
        process = subprocess.Popen([str(app.program)], env=env, stdout=said, stderr=said)

        def backends() -> list[int]:
            ours = running_from(*places)
            return [pid for pid, path in ours.items() if Path(path).stem == "backend"]

        try:
            wait_until("the app has started its backend", lambda: len(backends()) == 1, 90)
            first = backends()
            wait_until("the backend holds its data folder", (data / "service.lock").is_file, 60)
            # Long enough for the page to load, and for a backend that keeps dying to be seen.
            time.sleep(20)
            if process.poll() is not None or backends() != first:
                raise Failed(f"the app ended with {process.poll()}, its backends were {first}")
            say(f"ok   the app and its backend run: {sorted(running_from(*places).values())}")
            if picture is not None:
                photograph(picture)
        except Failed as error:
            process.kill()
            tail = log.read_text(encoding="utf-8", errors="replace")[-3000:]
            raise Failed(f"{error}\nThe app wrote: {tail}") from error
        for pid, path in running_from(*places).items():
            if Path(path).stem == PROGRAM:
                run(["taskkill", "/F", "/PID", str(pid)] if sys.platform == "win32"
                    else ["kill", "-KILL", str(pid)])  # fmt: skip
        process.wait(30)
        expect_none_left(*places)
    if wrote := log.read_text(encoding="utf-8", errors="replace").strip():
        say(f"     the app wrote: {wrote[-1500:]}")


def try_installer(installer: Path, work: Path, clip: Path | None, pictures: Path | None) -> None:
    (work / CHINESE).mkdir()
    say(f"== {installer.name}, {installer.stat().st_size:,} bytes")
    app = INSTALLERS[installer.suffix](installer, work)
    say(f"ok   installed, resources in {app.resources}")
    try_backend(app.resources, work, clip)
    picture = None if pictures is None else pictures.resolve() / f"{installer.suffix[1:]}.png"
    if picture is not None:
        picture.parent.mkdir(parents=True, exist_ok=True)
    try_window(app, work, picture)
    app.remove()
    say(f"ok   {installer.name} was removed")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("what", choices=("resources", "install"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--clip", type=Path)
    parser.add_argument("--pictures", type=Path)
    args = parser.parse_args()
    if args.what == "install" and os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("this installs and removes the app, so it runs only on a hosted runner")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        work = Path(folder).resolve()
        try:
            if args.what == "resources":
                try_backend(args.path.resolve(), work, args.clip)
            else:
                try_installer(args.path.resolve(), work, args.clip, args.pictures)
        except (Failed, OSError, subprocess.SubprocessError) as error:
            print(f"FAIL {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
