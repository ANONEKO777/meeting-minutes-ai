"""Run the programs build_tools.py made, on the system they are for.

    python scripts/release/prove_tools.py clips --out <folder>
    python scripts/release/prove_tools.py run --tools <folder> --clips <folder> --models <folder>

`clips` makes a three-second 440 Hz tone in each file format, and a spoken sentence, with an ffmpeg
and an espeak-ng that are already installed. The app's own FFmpeg cannot write these formats.

`run` decodes every clip from a path with Chinese characters and a space, and measures the sound
that comes out. Then each whisper.cpp runtime writes down the sentence, once with whisper-cli and
once over HTTP with whisper-server, and has to say that it used the processor or graphics it is for.
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from build_tools import LINUX_CPU, LINUX_VULKAN, MACOS_METAL, download, load_pins

TONE_HZ = 440
TONE_S = 3.0
SPEECH = "The meeting starts on Monday. We will discuss the budget and the new office."
SPOKEN_WORDS = ("meeting", "monday", "budget", "office", "elephant")
VIDEO = ("-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={TONE_S}")
FORMATS: dict[str, tuple[str, ...]] = {
    "m4a": ("-c:a", "aac"),
    "mp3": ("-c:a", "libmp3lame"),
    "mp4": (*VIDEO, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"),
    "mov": (*VIDEO, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16be"),
    "mkv": (*VIDEO, "-c:v", "libx264", "-c:a", "ac3"),
    "webm": (*VIDEO, "-c:v", "libvpx", "-c:a", "libopus"),
    "avi": (*VIDEO, "-c:v", "mpeg4", "-c:a", "libmp3lame"),
    "ts": (*VIDEO, "-c:v", "mpeg2video", "-c:a", "aac"),
    "ogg": ("-c:a", "libvorbis"),
    "flac": ("-c:a", "flac"),
    "wma": ("-c:a", "wmav2"),
    "aac": ("-c:a", "aac"),
    "aiff": ("-c:a", "pcm_s16be"),
    "wav": ("-c:a", "pcm_s24le"),
}

# Runtime, options, and what whisper.cpp writes about where it runs.
RUNS = (
    (MACOS_METAL, (), "using MTL0 backend"),
    (MACOS_METAL, ("-ng",), "no GPU found"),
    (LINUX_VULKAN, (), "using Vulkan0 backend"),
    (LINUX_CPU, (), "no GPU found"),
)


class ProofError(Exception):
    pass


def run(*command: str | Path) -> str:
    """Everything the program wrote, once it has ended well."""
    done = subprocess.run(
        [str(part) for part in command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    if done.returncode != 0:
        name = Path(command[0]).name
        raise ProofError(f"{name} exited {done.returncode}:\n{done.stdout[-3000:]}")
    return done.stdout


def make_clips(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    tone = ("-f", "lavfi", "-i", f"sine=frequency={TONE_HZ}:sample_rate=48000:duration={TONE_S}")
    for suffix, options in FORMATS.items():
        run("ffmpeg", "-y", "-v", "error", *tone, *options, out / f"tone.{suffix}")
    run("ffmpeg", "-y", "-v", "error", *VIDEO, "-c:v", "libx264", out / "silent.mp4")
    run("espeak-ng", "-v", "en-us", "-s", "140", "-w", out / "speech.wav", SPEECH)


def probe(ffprobe: Path, source: Path) -> dict[str, Any]:
    """What backend/core/audio.py asks about a file before it reads it."""
    shown = "stream=codec_type:format=duration"
    question = ("-v", "error", "-select_streams", "a:0", "-show_entries", shown, "-of", "json")
    return json.loads(run(ffprobe, *question, source))


def decode(ffmpeg: Path, source: Path, target: Path) -> None:
    """The way backend/core/audio.py reads a file: 16 kHz, one channel, 16 bit."""
    quiet = ("-y", "-nostdin", "-v", "error")
    sound = ("-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav")
    run(ffmpeg, *quiet, "-i", source, *sound, target)


def measure(path: Path) -> tuple[float, float]:
    """Seconds, and the pitch of a pure tone: it crosses zero twice in each period."""
    with wave.open(str(path), "rb") as sound:
        shape = (sound.getframerate(), sound.getnchannels(), sound.getsampwidth())
        if shape != (16000, 1, 2):
            raise ProofError(f"{path.name} is {shape}, not 16 kHz, one channel, 16 bit")
        samples = array("h", sound.readframes(sound.getnframes()))
    middle = samples[16000:32000]
    crossings = sum((a < 0) != (b < 0) for a, b in zip(middle, middle[1:], strict=False))
    return len(samples) / 16000, crossings / 2


def prove_ffmpeg(ffmpeg: Path, ffprobe: Path, clips: Path, work: Path) -> None:
    for program in (ffmpeg, ffprobe):
        print(run(program, "-version").splitlines()[0])
        if "GNU Lesser General Public" not in run(program, "-hide_banner", "-L"):
            raise ProofError(f"{program.name} does not say it is under the LGPL")
    folder = work / "會議 錄音"
    folder.mkdir()
    for suffix in FORMATS:
        source = folder / f"第一次會議（週一）.{suffix}"
        shutil.copyfile(clips / f"tone.{suffix}", source)
        stated = float(probe(ffprobe, source)["format"]["duration"])
        target = folder / f".聲音 {suffix}.wav.tmp"
        decode(ffmpeg, source, target)
        seconds, pitch = measure(target)
        print(f"{suffix}: says {stated:.2f} s, gave {seconds:.2f} s of {pitch:.0f} Hz")
        if max(abs(stated - TONE_S), abs(seconds - TONE_S)) > 0.15 or abs(pitch - TONE_HZ) > 5:
            raise ProofError(f"the {suffix} clip should give {TONE_S} s of {TONE_HZ} Hz")
    if probe(ffprobe, clips / "silent.mp4").get("streams"):
        raise ProofError("ffprobe found sound in a video that has none")


def require_words(text: str, program: str) -> None:
    if missing := [word for word in SPOKEN_WORDS if word not in text.lower()]:
        raise ProofError(f"{program} did not hear {missing}. It wrote:\n{text[-3000:]}")


def prove_cli(folder: Path, options: Sequence[str], backend: str, model: Path, wav: Path) -> None:
    text = run(folder / "whisper-cli", "-m", model, "-l", "en", *options, "-f", wav)
    if backend not in text:
        raise ProofError(f"whisper-cli did not say {backend!r}:\n{text[-5000:]}")
    require_words(text, "whisper-cli")
    print(f"{folder.name} whisper-cli {' '.join(options)}: {backend}, heard the sentence")


def ask(url: str, wav: Path) -> dict[str, Any]:
    boundary = "a-boundary-no-sound-file-holds"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\njson\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    )
    body = head.encode() + wav.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        url, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    with urllib.request.urlopen(request, timeout=120) as reply:
        return json.load(reply)


def wait_until_ready(server: subprocess.Popen[bytes], url: str) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and server.poll() is None:
        try:
            with urllib.request.urlopen(url, timeout=5):
                return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    raise ProofError(f"whisper-server is not ready (exit code {server.poll()})")


def prove_server(
    folder: Path, options: Sequence[str], backend: str, model: Path, wav: Path, log: Path
) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port: int = free.getsockname()[1]
    command = [
        folder / "whisper-server",
        "-m",
        model,
        "-l",
        "en",
        *options,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    started = time.monotonic()
    with log.open("wb") as out:
        server = subprocess.Popen([str(part) for part in command], stdout=out, stderr=out)
        try:
            wait_until_ready(server, f"http://127.0.0.1:{port}/health")
            loaded = time.monotonic()
            answers = [ask(f"http://127.0.0.1:{port}/inference", wav) for _ in range(2)]
            answered = time.monotonic()
        except (OSError, ProofError) as error:
            raise ProofError(f"{error}\n{log.read_text(errors='replace')[-5000:]}") from error
        finally:
            server.terminate()
            server.wait(30)
    said = log.read_text(encoding="utf-8", errors="replace")
    if backend not in said:
        raise ProofError(f"whisper-server did not say {backend!r}:\n{said[-5000:]}")
    for answer in answers:
        require_words(answer["text"], "whisper-server")
    print(
        f"{folder.name} whisper-server {' '.join(options)}: {backend}, ready in "
        f"{loaded - started:.1f} s, two answers in {answered - loaded:.1f} s"
    )


def prove(tools: Path, clips: Path, models: Path) -> None:
    pins = load_pins()
    [ffmpeg] = (tools / "ffmpeg").glob("ffmpeg*")
    [ffprobe] = (tools / "ffmpeg").glob("ffprobe*")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        prove_ffmpeg(ffmpeg, ffprobe, clips, work)
        present = [item for item in RUNS if (tools / "runtimes" / item[0]).is_dir()]
        if not present:
            print("no whisper.cpp among these programs")
            return
        url = pins.test_model["url"]
        model = download(url, pins.test_model["sha256"], models / url.rsplit("/", 1)[-1])
        wav = work / "speech.wav"
        decode(ffmpeg, clips / "speech.wav", wav)
        for runtime, options, backend in present:
            home = tools / "runtimes" / runtime
            prove_cli(home, options, backend, model, wav)
            prove_server(home, options, backend, model, wav, work / "server.log")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("clips").add_argument("--out", type=Path, required=True)
    proof = commands.add_parser("run")
    for name in ("--tools", "--clips", "--models"):
        proof.add_argument(name, type=Path, required=True)
    options = parser.parse_args()
    try:
        if options.command == "clips":
            make_clips(options.out)
        else:
            prove(options.tools, options.clips, options.models)
    except (ProofError, OSError, subprocess.SubprocessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
