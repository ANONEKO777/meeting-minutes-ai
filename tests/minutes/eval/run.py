"""Score the minutes of the synthetic meetings with a real model.

    python scripts/model_slot.py --need-gb 3 -- uv run python -m tests.minutes.eval.run \
        --exe <llama-server> --gguf <model> [--set dev|test|all] [--noise 7] [--details]

The meetings are invented and cleanly written, so a good score says little about the transcript
of a real, noisy meeting. What it can show is whether a change of prompt, block size or model
makes the minutes better or worse.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.core.model import Minutes
from backend.llm.client import Chat, Message
from backend.llm.server import LlamaServer, LlamaSetup
from backend.minutes.writer import Limits, write_minutes
from scripts.model_slot import available_gb
from tests.minutes.eval.meetings import FOLDER, load, with_noise
from tests.minutes.eval.score import Score, score

SAMPLED_AT = 0.4


class Recorder:
    """Passes requests on to the model, and writes each with its reply for a person to read."""

    def __init__(self, chat: Chat, path: Path) -> None:
        self._chat, self._path = chat, path
        path.write_text("", "utf-8")

    def __call__(
        self,
        messages: Sequence[Message],
        *,
        schema: Mapping[str, Any],
        max_tokens: int,
        temperature: float,
    ) -> str:
        began = time.monotonic()
        reply = self._chat(messages, schema=schema, max_tokens=max_tokens, temperature=temperature)
        with self._path.open("a", encoding="utf-8") as sink:
            asked = "\n".join(message["content"] for message in messages[1:])
            sink.write(f"### {time.monotonic() - began:.1f} s\n{asked}\n--- reply\n{reply}\n\n")
        return reply


class MemoryWatch(threading.Thread):
    """The most memory in use on the first NVIDIA card, and the least free memory of the computer.
    Both count other programs too."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self._over = threading.Event()
        self.before = self.peak = self._used()
        self.free_before = self.least_free = available_gb()

    def _used(self) -> int:
        query = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
        try:
            return int(subprocess.check_output(query, text=True).splitlines()[0])
        except (OSError, ValueError, subprocess.CalledProcessError):
            return 0

    def run(self) -> None:
        while not self._over.wait(0.5):
            self.peak = max(self.peak, self._used())
            self.least_free = min(self.least_free, available_gb())

    def stop(self) -> int:
        self._over.set()
        return self.peak - self.before


def peak_memory_mib(pid: int) -> tuple[int, int]:
    """The peak working set and the peak private memory of a process. Windows only, else zeros."""
    if sys.platform != "win32":
        return 0, 0

    class Counters(ctypes.Structure):
        _fields_ = [
            ("size", ctypes.c_uint32),
            ("faults", ctypes.c_uint32),
            *[(name, ctypes.c_size_t) for name in ("peak", "now", "a", "b", "c", "d", "e", "f")],
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    process = ctypes.c_void_p(kernel32.OpenProcess(0x1000, False, pid))
    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    kernel32.K32GetProcessMemoryInfo(process, ctypes.byref(counters), counters.size)
    kernel32.CloseHandle(process)
    return counters.peak >> 20, counters.f >> 20


def show(minutes: Minutes) -> None:
    print("摘要：", minutes.summary)
    for chapter in minutes.chapters:
        print(f"  ◆ {chapter.title}")
        for point in chapter.points:
            print(f"     - {point.text}")
    print("提議：", "、".join(proposal.text for proposal in minutes.proposals))
    print("詞：", "、".join(f"{term.text}×{term.count}" for term in minutes.terms))


def row(name: str, minutes_long: float, seconds: float, d: Score, a: Score, q: Score) -> str:
    wrong_owner = f"{len(a.wrong_owner)}+{len(a.no_owner)}?"
    wrong_due = f"{len(a.wrong_due)}+{len(a.no_due)}?"
    cells = [
        f"{name:<22}",
        *(
            f"{len(s.found):>2}/{s.expected:<2} {len(s.repeated)}r {len(s.trapped)}t "
            f"{len(s.invented)}x"
            for s in (d, a)
        ),
        f"{wrong_owner:>6}",
        f"{wrong_due:>6}",
        f"{len(q.found)}/{q.expected}",
        f"{seconds:5.1f}s {seconds / minutes_long * 60:5.0f}s/h",
    ]
    return " | ".join(cells)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--gguf", type=Path, required=True)
    parser.add_argument("--set", choices=("dev", "test", "all"), default="dev")
    parser.add_argument("--only")
    parser.add_argument("--noise", type=int, help="score noisy copies, made with this seed")
    parser.add_argument("--seed", type=int, help="sample the first answers too, with this seed")
    parser.add_argument("--think", type=int, default=0, help="let the model think for N tokens")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--block", type=int, default=Limits().block_tokens)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--extra", default="", help="more options for llama-server")
    parser.add_argument("--out", type=Path, default=Path(".work/minutes-eval"))
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    logging.basicConfig(level=logging.WARNING, stream=sys.stdout)

    names = sorted(path.name.split(".")[0] for path in FOLDER.glob("*.key.json"))
    meetings = [load(name) for name in names if options.only in (None, name)]
    meetings = [m for m in meetings if options.set == "all" or m.tuned_on == (options.set == "dev")]
    if options.noise is not None:
        meetings = [with_noise(meeting, options.noise) for meeting in meetings]
    options.out.mkdir(parents=True, exist_ok=True)
    cancel = threading.Event()
    setup = LlamaSetup(
        options.exe,
        options.gguf,
        options.out / "llama-server.log",
        options.context,
        extra_args=(
            *options.extra.split(),
            *(("--reasoning-budget", str(options.think)) if options.think else ()),
        ),
    )
    varied: dict[str, Any] = {}
    if options.seed is not None:
        varied |= {"seed": options.seed, "temperature": SAMPLED_AT}
    if options.think:
        varied |= {
            "chat_template_kwargs": {"enable_thinking": True},
            "max_tokens": options.think + 3000,
        }
    gpu = MemoryWatch()
    gpu.start()
    rows: list[str] = []
    began = time.monotonic()
    with LlamaServer(setup, cancel) as server:
        print(f"loaded in {time.monotonic() - began:.1f} s")
        print(f"free after loading {available_gb():.1f} GB")
        for meeting in meetings:
            client = server.client()
            client.options = varied
            began = time.monotonic()
            minutes = write_minutes(
                meeting.transcript,
                Recorder(client, options.out / f"{meeting.name}.log"),
                keep=None,
                progress=lambda fraction: None,
                cancel=cancel,
                limits=Limits(options.block),
            )
            seconds = time.monotonic() - began
            report = score(meeting, minutes)

            (options.out / f"{meeting.name}.json").write_text(
                json.dumps(asdict(minutes), ensure_ascii=False, indent=1), "utf-8"
            )
            measured = {"seconds": seconds, "minutes": meeting.minutes_long}
            (options.out / f"{meeting.name}.score.json").write_text(
                json.dumps(asdict(report) | measured | asdict(client.usage), ensure_ascii=False),
                "utf-8",
            )
            d, a, q = report.decisions, report.action_items, report.open_questions
            rows.append(row(meeting.name, meeting.minutes_long, seconds, d, a, q))
            print(f"\n== {meeting.name}, {meeting.minutes_long:.0f} min, {client.usage}")
            for part, result in (("決議", d), ("待辦", a), ("未決", q)):
                for kind in ("missed", "repeated", "trapped", "invented", "wrong_owner",
                             "no_owner", "wrong_due", "no_due"):  # fmt: skip
                    for text in getattr(result, kind):
                        print(f"{part} {kind}: {text}")
            if options.details:
                show(minutes)
        memory = peak_memory_mib(server.pid)
    print("\nsynthetic meetings; r repeated, t trap taken, x invented, ? left empty")
    print(
        "meeting                | decisions      | action items   | owner  | due    | open | time"
    )
    print("\n".join(rows))
    card = gpu.stop()
    used = {"card_mib": card, "host_gb": round(gpu.free_before - gpu.least_free, 1)}
    (options.out / "memory.json").write_text(json.dumps(used), "utf-8")
    print(f"GPU +{card} MiB (was {gpu.before}); host peak working set {memory[0]} MiB, "
          f"private {memory[1]} MiB")  # fmt: skip
    print(f"computer: free {gpu.free_before:.1f} GB before, {gpu.least_free:.1f} GB at the least")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
