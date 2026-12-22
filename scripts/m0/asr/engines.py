"""The command lines that are measured and how their JSON is read.

Every program runs with the chunk folder as its working folder and gets bare file names: CrispASR
cannot open non-ASCII paths, and Windows limits a command line to 32,767 characters.
"""

from __future__ import annotations

import ctypes
import json
import re
import statistics
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from common import ENGINES, WORK, Heard, Timed

_RUNTIMES, _MODELS = ENGINES / "runtimes", ENGINES / "models"
WHISPER = _RUNTIMES / "whispercpp-b5454-win-cuda12.4" / "Release" / "whisper-cli.exe"
CRISPASR = _RUNTIMES / "crispasr-v0.8.49-win-cuda" / "crispasr-windows-x86_64-cuda" / "crispasr.exe"
WHISPER_TURBO = _MODELS / "whisper-large-v3-turbo" / "ggml-large-v3-turbo.bin"
QWEN3_ASR = _MODELS / "qwen3-asr-1.7b-q8_0" / "qwen3-asr-1.7b-q8_0.gguf"
ALIGNER = _MODELS / "qwen3-forced-aligner-0.6b-q8_0" / "qwen3-forced-aligner-0.6b-q8_0.gguf"
TEA_ASR = WORK / "tea" / "tea-asr-1.1-q8_0.gguf"
MARKERS = re.compile("[\ue000-\uf8ff]+")
"""TEA-ASR's tokenizer puts a private-use character after some characters, and its own decoder
deletes them. CrispASR does not run that rule."""
_FAILED = re.compile(r"(error|failed|warning)[^\n]*", re.I)


@dataclass(frozen=True, slots=True)
class Config:
    engine: str
    model: Path
    plan: str = "long"
    aligner: bool = False
    cpu: bool = False


CONFIGS = {
    "whisper": Config("whisper", WHISPER_TURBO),
    "whisper-served": Config("whisper-server", WHISPER_TURBO),
    "whisper-pause": Config("whisper", WHISPER_TURBO, plan="pause"),
    "whisper-whole": Config("whisper", WHISPER_TURBO, plan="whole"),
    "whisper-cpu": Config("whisper", WHISPER_TURBO, cpu=True),
    "qwen": Config("crispasr", QWEN3_ASR),
    "qwen-align": Config("crispasr", QWEN3_ASR, aligner=True),
    "qwen-pause": Config("crispasr", QWEN3_ASR, plan="pause"),
    "qwen-whole": Config("crispasr", QWEN3_ASR, plan="whole"),
    "qwen-cpu": Config("crispasr", QWEN3_ASR, cpu=True),
    "tea": Config("crispasr", TEA_ASR),
    "tea-align": Config("crispasr", TEA_ASR, aligner=True),
    "tea-pause": Config("crispasr", TEA_ASR, plan="pause"),
}


def command(config: Config, names: list[str], terms: str | None) -> list[str]:
    if config.engine == "whisper-server":
        script = Path(__file__).with_name("served.py")
        return [sys.executable, str(script), "8178", terms or "", *names]
    if config.engine == "whisper":
        if terms:
            raise ValueError("whisper-cli garbles a Chinese prompt on Windows: use whisper-served")
        line = [str(WHISPER), "-m", str(config.model), "-l", "zh", "-ojf"]
        if config.cpu:
            line += ["-ng", "-t", "8"]
    else:
        line = [str(CRISPASR), "--backend", "qwen3", "-m", str(config.model), "-l", "zh", "-ojf"]
        if config.aligner:
            # Not --strict-pipeline: it fails the run when one short piece gets no word times.
            line += ["-am", str(ALIGNER)]
        if config.cpu:
            line += ["--gpu-backend", "cpu", "-t", "8"]
        if terms:
            line += ["--context", terms]
    for name in names:
        line += ["-of", name]
    for name in names:
        line += ["-f", f"{name}.wav"]
    return line


@dataclass(frozen=True, slots=True)
class Cost:
    wall_s: float
    host_peak_mib: float
    """Peak working set. CrispASR maps the whole model file while it loads, so without a cap this is
    the size of the model."""
    host_mean_mib: float
    gpu_baseline_mib: int
    gpu_peak_mib: int
    gpu_load_pct: float
    complaints: tuple[str, ...]


class _Counters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("faults", wintypes.DWORD),
        *[(name, ctypes.c_size_t) for name in ("peak_ws", "ws", "a", "b", "c", "d", "pagefile")],
        ("peak_pagefile", ctypes.c_size_t),
    ]


HOST_CAP_MIB = 1024
STEP_S = 0.1


def _host_mib(process: subprocess.Popen[bytes]) -> tuple[float, float]:
    """The working set now and its peak."""
    counters = _Counters()
    counters.cb = ctypes.sizeof(counters)
    handle = wintypes.HANDLE(int(getattr(process, "_handle")))  # noqa: B009
    ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
    return counters.ws / 2**20, counters.peak_ws / 2**20


def _cap_host(process: subprocess.Popen[bytes]) -> None:
    """Let the program hold 1 GB of host memory at most. Pages of the mapped model file that it has
    copied to the GPU then go back to the system at once, not when loading ends."""
    handle = wintypes.HANDLE(int(getattr(process, "_handle")))  # noqa: B009
    low, high = ctypes.c_size_t(64 * 2**20), ctypes.c_size_t(HOST_CAP_MIB * 2**20)
    hard_high, soft_low = 4, 2
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.SetProcessWorkingSetSizeEx(handle, low, high, hard_high | soft_low):
        raise ctypes.WinError(ctypes.get_last_error())


_QUERY = ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"]


def _gpu_now() -> tuple[int, int]:
    used, load = subprocess.run(_QUERY, capture_output=True, text=True, check=True).stdout.split(
        ","
    )
    return int(used), int(load)


def run(line: list[str], folder: Path, *, cap_host: bool) -> Cost:
    """Run one program to its end. A non-zero exit is an error, never a fast result."""
    baseline = int(statistics.median(_gpu_now()[0] for _ in range(3)))
    samples: list[tuple[int, int]] = []
    sampler = subprocess.Popen([*_QUERY, "-lms", "200"], stdout=subprocess.PIPE, text=True)

    def read() -> None:
        assert sampler.stdout is not None
        for row in sampler.stdout:
            used, load = row.split(",")
            samples.append((int(used), int(load)))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    with (folder / "stderr.txt").open("wb") as log:
        started = time.perf_counter()
        process = subprocess.Popen(line, cwd=folder, stdout=subprocess.DEVNULL, stderr=log)
        if cap_host:
            _cap_host(process)
        held: list[float] = []
        while process.poll() is None:
            held.append(_host_mib(process)[0])
            time.sleep(STEP_S)
        code = process.returncode
        wall = time.perf_counter() - started
    sampler.terminate()
    reader.join(5)
    said = (folder / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    if code:
        raise RuntimeError(f"exit {code}: {said[-800:]}")
    return Cost(
        wall,
        _host_mib(process)[1],
        statistics.fmean(held),
        baseline,
        max(used for used, _ in samples),
        statistics.fmean(load for _, load in samples),
        tuple(sorted({m.group(0)[:160] for m in _FAILED.finditer(said)}))[:8],
    )


def _shift(item: Timed, by: int) -> Timed:
    return replace(item, start_ms=item.start_ms + by, end_ms=item.end_ms + by)


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def _clean(text: str) -> str:
    return MARKERS.sub("", _bytes(text).decode("utf-8", errors="replace")).strip()


def _whisper_words(tokens: list[dict[str, Any]]) -> list[Timed]:
    """One entry per character. A token can hold part of a character's bytes, so a character takes
    the time of the token that holds its first byte."""
    data, owner = b"", list[int]()
    for index, token in enumerate(tokens):
        piece = _bytes(token["text"])
        if not piece.startswith(b"[_"):
            data += piece
            owner += [index] * len(piece)
    words: list[Timed] = []
    position = 0
    for char in data.decode("utf-8", errors="replace"):
        if position < len(owner) and char.strip():
            at = tokens[owner[position]]["offsets"]
            words.append(Timed(at["from"], max(at["from"], at["to"]), char))
        position += len(char.encode("utf-8")) if char != "�" else 1
    return words


def parse(path: Path, start_ms: int) -> list[Heard]:
    raw = json.loads(path.read_bytes().decode("utf-8", errors="surrogateescape"))
    heard: list[Heard] = []
    for item in raw["transcription"]:
        text = _clean(item["text"])
        if not text:
            continue
        if "tokens" in item and "words" not in item and raw.get("model"):
            words = _whisper_words(item["tokens"])
        else:
            words = [
                Timed(w["offsets"]["from"], w["offsets"]["to"], _clean(w["text"]))
                for w in item.get("words", [])
            ]
        at = item["offsets"]
        heard.append(
            Heard(
                at["from"] + start_ms,
                at["to"] + start_ms,
                text,
                tuple(_shift(w, start_ms) for w in words),
            )
        )
    return heard
