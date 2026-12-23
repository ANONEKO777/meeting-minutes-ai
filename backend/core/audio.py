"""Every sound the app works on becomes a 16 kHz mono 16-bit wav here."""

from __future__ import annotations

import json
import logging
import os
import struct
import sys
import threading
import wave
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
from numpy.typing import NDArray

from backend.core import processes
from backend.core.echo import AHEAD, BLOCK, PIECE, EchoRemover
from backend.core.errors import AppError
from backend.core.files import flush_to_disk, replace
from backend.core.ports import Cancelled

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
SAMPLE_BYTES = 2
TOOL_DIR_ENV = "MMA_FFMPEG_DIR"
HOMEBREW_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
"""A desktop app on a Mac does not get the shell's PATH, so these are looked in after it."""

_CONVERT_TIMEOUT_S = 3600.0
_PROBE_TIMEOUT_S = 60.0
_BLOCK_SAMPLES = 1 << 20
_FULL_SCALE = 32767


def _program(folder: str, name: str, env: Mapping[str, str], system: str) -> Path | None:
    """Not `shutil.which`, which on Windows looks in the current folder before the one it is
    given."""
    extensions = [""]
    if system == "win32":
        listed = env.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
        extensions = [extension for extension in listed if extension]
    for extension in extensions:
        program = Path(folder) / f"{name}{extension}"
        if program.is_file() and os.access(program, os.X_OK):
            return program
    return None


def find_tool(
    name: str,
    tool_dir: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    system: str = sys.platform,
    homebrew: Sequence[str] = HOMEBREW_DIRS,
) -> Path:
    """Look in `tool_dir`, then in `$MMA_FFMPEG_DIR`, then on PATH, and on a Mac then in the
    Homebrew folders. A PATH entry that is not a full path is passed over, because it means the
    current folder or one under it."""
    env = os.environ if env is None else env
    folders = [str(tool_dir)] if tool_dir else []
    if env.get(TOOL_DIR_ENV):
        folders.append(env[TOOL_DIR_ENV])
    on_path = (entry.strip('"') for entry in env.get("PATH", os.defpath).split(os.pathsep))
    folders += [entry for entry in on_path if os.path.isabs(entry)]
    if system == "darwin":
        folders += homebrew
    for folder in folders:
        if found := _program(folder, name, env, system):
            return found
    raise AppError("ffmpeg_missing", f"找不到 {name}，無法讀取音檔。請先安裝 FFmpeg。", status=409)


def _tool(
    command: list[str], file: Path, timeout_s: float, cancel: threading.Event | None = None
) -> processes.Ended:
    try:
        return processes.run(command, timeout_s=timeout_s, cancel=cancel)
    except processes.TimedOut as exc:
        raise AppError("audio_timeout", f"讀取「{file.name}」花費的時間過長，已停止。") from exc


def probe_duration_ms(file: Path, tool_dir: Path | None = None) -> int:
    """The length as the file states it, or 0 when it does not say. Raises `AppError` when the
    file has no sound or is not a media file."""
    shown = "stream=codec_type:format=duration"
    ended = _tool(
        [
            *(str(find_tool("ffprobe", tool_dir)), "-v", "error", "-select_streams", "a:0"),
            *("-show_entries", shown, "-of", "json", str(file.absolute())),
        ],
        file,
        _PROBE_TIMEOUT_S,
    )
    if ended.code != 0:
        log.warning("ffprobe exited with %d: %s", ended.code, ended.tail)
        raise AppError("audio_unreadable", f"無法讀取「{file.name}」，它可能不是音檔或已經損壞。")
    said: dict[str, Any] = json.loads(ended.stdout)
    if not said.get("streams"):
        raise AppError("no_audio_track", f"「{file.name}」裡沒有聲音。")
    try:
        return round(float(said["format"]["duration"]) * 1000)
    except (KeyError, ValueError):
        return 0


@contextmanager
def _whole(wav: Path):
    """A file to build `wav` in, which takes its place only when the block ends well."""
    partial = wav.with_name(f".{wav.name}.tmp")
    wav.parent.mkdir(exist_ok=True)
    try:
        yield partial
        flush_to_disk(partial)
        replace(partial, wav)
    finally:
        partial.unlink(missing_ok=True)


@contextmanager
def _pcm_wav(wav: Path) -> Generator[wave.Wave_write]:
    with _whole(wav) as partial, partial.open("wb") as raw, wave.open(raw, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(SAMPLE_BYTES)
        writer.setframerate(SAMPLE_RATE)
        yield writer


def convert(
    file: Path, wav: Path, *, tool_dir: Path | None = None, cancel: threading.Event | None = None
) -> None:
    """The first sound track of any format ffmpeg reads."""
    ffmpeg = find_tool("ffmpeg", tool_dir)
    with _whole(wav) as partial:
        ended = _tool(
            [
                *(str(ffmpeg), "-y", "-nostdin", "-v", "error", "-i", str(file.absolute())),
                *("-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE)),
                *("-c:a", "pcm_s16le", "-f", "wav", str(partial.absolute())),
            ],
            file,
            _CONVERT_TIMEOUT_S,
            cancel,
        )
        if ended.code != 0 or wav_duration_ms(partial) is None:
            log.warning("ffmpeg exited with %d: %s", ended.code, ended.tail)
            raise AppError("audio_unreadable", f"無法轉換「{file.name}」，檔案可能已經損壞。")


def wav_duration_ms(wav: Path) -> int | None:
    """None when the file is not there, is of another kind, or is shorter than its header says."""
    try:
        with wav.open("rb") as handle:
            head = handle.read(12)
            if head[:4] != b"RIFF" or head[8:] != b"WAVE":
                return None
            kind = None
            while len(chunk := handle.read(8)) == 8:
                name, size = struct.unpack("<4sI", chunk)
                if name == b"data":
                    whole = handle.tell() + size <= wav.stat().st_size
                    right = kind == (1, 1, SAMPLE_RATE)
                    return size // SAMPLE_BYTES * 1000 // SAMPLE_RATE if whole and right else None
                body = handle.read(size + (size & 1))
                if name == b"fmt ":
                    kind = struct.unpack("<HHI", body[:8])
    except (FileNotFoundError, struct.error):
        pass
    return None


def pcm_samples(pcm: Path) -> int:
    """Whole samples: a file cut off while it was written may end in half of one."""
    return pcm.stat().st_size // SAMPLE_BYTES if pcm.is_file() else 0


def pcm_duration_ms(pcms: Sequence[Path]) -> int:
    return max(map(pcm_samples, pcms), default=0) * 1000 // SAMPLE_RATE


def mix(pcms: Sequence[Path], wav: Path, *, cancel: threading.Event | None = None) -> None:
    """The tracks added together, from sample 0, as long as the longest. When the sum would clip
    anywhere, the whole of it is made quieter by the same amount, so nothing is distorted and the
    voices keep their balance. One track is written as it is."""
    lengths = [pcm_samples(pcm) for pcm in pcms]
    total = max(lengths, default=0)
    handles = [pcm.open("rb") for pcm, length in zip(pcms, lengths, strict=True) if length]
    lengths = [length for length in lengths if length]

    def blocks(use: Callable[[NDArray[np.int32]], None]) -> None:
        for start in range(0, total, _BLOCK_SAMPLES):
            if cancel is not None and cancel.is_set():
                raise Cancelled
            size = min(_BLOCK_SAMPLES, total - start)
            summed = np.zeros(size, dtype=np.int32)
            for handle, length in zip(handles, lengths, strict=True):
                wanted = min(size, max(0, length - start))
                if wanted:
                    handle.seek(start * SAMPLE_BYTES)
                    part = np.frombuffer(handle.read(wanted * SAMPLE_BYTES), dtype="<i2")
                    summed[: len(part)] += part
            use(summed)

    try:
        peak = 0

        def measure(summed: NDArray[np.int32]) -> None:
            nonlocal peak
            peak = max(peak, int(np.abs(summed).max()))

        if len(handles) > 1:
            blocks(measure)
        gain = _FULL_SCALE / peak if peak > _FULL_SCALE else 1.0
        with _pcm_wav(wav) as writer:

            def write(summed: NDArray[np.int32]) -> None:
                scaled = summed if gain == 1.0 else np.trunc(summed * gain)
                writer.writeframes(scaled.astype("<i2").tobytes())

            blocks(write)
    finally:
        for handle in handles:
            handle.close()


def without_echo(
    mic: Path, system: Path, wav: Path, *, cancel: threading.Event | None = None
) -> None:
    """The microphone track without the computer's sound, as long as the microphone track."""
    remover = EchoRemover()

    def samples(file: BinaryIO, wanted: int) -> NDArray[np.int16]:
        """Silence where the file has ended."""
        data = file.read(wanted * SAMPLE_BYTES)
        found = np.frombuffer(data[: len(data) // SAMPLE_BYTES * SAMPLE_BYTES], dtype="<i2")
        return np.pad(found.astype(np.int16), (0, wanted - len(found)))

    total = pcm_samples(mic)
    with mic.open("rb") as mine, system.open("rb") as played, _pcm_wav(wav) as writer:
        played.seek(AHEAD * SAMPLE_BYTES)
        for start in range(0, total, PIECE):
            if cancel is not None and cancel.is_set():
                raise Cancelled
            size = min(PIECE, total - start)
            whole = -(-size // BLOCK) * BLOCK
            clean = remover.remove_recorded(samples(mine, whole), samples(played, whole))
            writer.writeframes(clean[:size].astype("<i2").tobytes())
