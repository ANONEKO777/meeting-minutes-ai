"""How fast each speech program answers one short piece while its model stays loaded.

    python scripts/model_slot.py --need-gb 3 -- uv run python -m tests.live.bench_engines \
        <models-cache> <clips folder> [cpu] [the first letters of one program]

The programs take turns, one loaded at a time: A, B, A, B, A, B. Every piece is sent several times
in each turn. An answer counts only when it is right to within a share of wrong characters, which
the last column shows. GPU memory is what the card uses above what it used before the start."""

from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
import time
import wave
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from opencc_purepy import OpenCC

from backend.live.audio import Samples
from backend.live.server import TRANSCRIBE_PATH, SpeechServer, crispasr_command

TURNS = 3
REPEATS = 3
GROUPS = {"1 s": ("s1a", "s1b"), "3 s": ("s3a", "s3b", "s3c"), "8 s": ("s8a", "s8b", "s8c")}


def read_wav(path: Path) -> Samples:
    with wave.open(str(path)) as reader:
        return np.frombuffer(reader.readframes(reader.getnframes()), dtype="<i2").astype(np.int16)


def gpu_used_mb() -> int:
    query = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
    return int(subprocess.run(query, capture_output=True, text=True, check=True).stdout)


def private_mb(pid: int) -> int:
    ask = f"(Get-Process -Id {pid}).PrivateMemorySize64, (Get-Process -Id {pid}).WorkingSet64"
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", ask], capture_output=True, text=True, check=True
    )
    return int(done.stdout.split()[0]) // 2**20


def whisper_in_crispasr(command: list[str]) -> list[str]:
    return ["whisper" if part == "qwen3" else part for part in command]


def plain(text: str) -> str:
    return re.sub(r"[\W_]", "", OpenCC("t2s").convert(text)).lower()


def wrong_share(heard: str, said: str) -> float:
    a, b = plain(heard), plain(said)
    same = sum(block.size for block in SequenceMatcher(None, a, b, False).get_matching_blocks())
    return 1 - same / max(len(a), len(b))


def main() -> None:
    cache, clips = Path(sys.argv[1]), Path(sys.argv[2])
    lines: dict[str, str] = json.loads((clips / "lines.json").read_text("utf-8"))
    whisper = cache / "models/whisper-large-v3-turbo/ggml-large-v3-turbo.bin"
    qwen = cache / "models/qwen3-asr-1.7b-q8_0/qwen3-asr-1.7b-q8_0.gguf"
    whisper_server = cache / "runtimes/whispercpp-b5454-win-cuda12.4/Release/whisper-server.exe"
    crispasr = next((cache / "runtimes/crispasr-v0.8.49-win-cuda").rglob("crispasr.exe"))
    whisper_command = [str(whisper_server), "-m", str(whisper), "-l", "zh", "-nt"]
    whisper_command += ["--inference-path", TRANSCRIBE_PATH]
    gpu_on = "cpu" not in sys.argv[3:]
    if not gpu_on:
        whisper_command.append("-ng")
    inside = whisper_in_crispasr(crispasr_command(crispasr, whisper, gpu=gpu_on))
    engines = {
        "whisper turbo": (whisper_command, whisper),
        "whisper, crisp": (inside, whisper),
        "qwen3 1.7b": (crispasr_command(crispasr, qwen, gpu=gpu_on), qwen),
    }
    only = next((option for option in sys.argv[3:] if option != "cpu"), "")
    engines = {name: engine for name, engine in engines.items() if name.startswith(only)}
    took: dict[tuple[str, str], list[float]] = {}
    texts: dict[tuple[str, str], str] = {}
    for turn in range(TURNS if gpu_on else 1):
        for name, (command, model) in engines.items():
            before = gpu_used_mb()
            server = SpeechServer(command, model)
            began = time.perf_counter()
            server.start()
            loaded = time.perf_counter() - began
            try:
                began = time.perf_counter()
                server.recognize(read_wav(clips / "s3a.wav"))
                first = time.perf_counter() - began
                for _ in range(REPEATS if gpu_on else 1):
                    for group, names in GROUPS.items():
                        for clip in names:
                            samples = read_wav(clips / f"{clip}.wav")
                            began = time.perf_counter()
                            texts[name, clip] = server.recognize(samples)
                            took.setdefault((name, group), []).append(time.perf_counter() - began)
                gpu = gpu_used_mb() - before
                host = private_mb(server.pid or 0)
            finally:
                server.close()
            print(
                f"turn {turn} {name}: load {loaded:.1f} s, first {first * 1000:.0f} ms,"
                f" gpu +{gpu} MB, after close +{gpu_used_mb() - before} MB, host {host} MB",
                flush=True,
            )
    for (name, group), times in took.items():
        ms = sorted(1000 * t for t in times)
        print(
            f"{name:14} {group}: n={len(ms)} p50 {statistics.median(ms):.0f} ms,"
            f" range {ms[0]:.0f} to {ms[-1]:.0f} ms"
        )
    for (name, clip), text in texts.items():
        print(f"{name:14} {clip} wrong {wrong_share(text, lines[clip]):.0%} {text}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    main()
