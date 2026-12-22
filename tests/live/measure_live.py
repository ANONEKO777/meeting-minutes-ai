"""How long after the end of a sentence its final caption arrives, on the real path.

    python scripts/model_slot.py --need-gb 3 -- uv run python -m tests.live.measure_live \
        <models-cache> <clips folder> <empty work folder> <qwen3 or whisper> \
        [<near-field folder> <session>]

With the last two it plays two minutes of a real AliMeeting session instead of the clips: the
headset of one speaker is `mic`, the others mixed are `system`. What was said then is in the work
of `measure_live.py` only, so keep its output out of git.

It starts a backend, and appends clips to `mic.pcm` and `system.pcm` of one meeting in steps of
100 ms at the speed they are spoken, both tracks at once. It reads the captions as the window
would. A delay runs from the moment the last loud sample of a clip was spoken, or from the end a
person marked for a sentence of a real meeting, to the arrival of the last final caption that
overlaps it. Then it stops the session, starts another and kills
the backend, and looks for speech programs and GPU memory that stayed."""

from __future__ import annotations

import http.client
import json
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from backend.live.audio import SAMPLE_RATE, SAMPLES_PER_MS, Samples
from backend.live.segmenter import Rules
from tests.live.bench_engines import gpu_used_mb, read_wav, wrong_share

MODELS = {
    "qwen3": "models/qwen3-asr-1.7b-q8_0/qwen3-asr-1.7b-q8_0.gguf",
    "whisper": "models/whisper-large-v3-turbo/ggml-large-v3-turbo.bin",
}
STEP_MS = 100
ROUNDS = 2
GAP_MS = 900
MEETING_FROM_MS = 600_000
MEETING_MS = 120_000


@dataclass
class Said:
    track: str
    name: str
    start_ms: int
    end_ms: int
    text: str


@dataclass
class Heard:
    at: float
    caption: dict[str, Any]


@dataclass
class Reader:
    port: int
    heard: list[Heard] = field(default_factory=list[Heard])
    ended: str = ""

    def run(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        connection.request("GET", "/api/live/m1/events")
        event = ""
        for raw in connection.getresponse():
            line = raw.decode("utf-8").strip()
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: ") and event == "caption":
                self.heard.append(Heard(time.perf_counter(), json.loads(line[6:])))
            elif line.startswith("data: "):
                self.ended = event


def loud_part(samples: Samples) -> Samples:
    loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > 300)
    return samples[loud[0] : loud[-1] + 1]


def timeline(
    track: str, names: list[str], clips: Path, lines: dict[str, str]
) -> tuple[Samples, list[Said]]:
    """One track, and what is said on it when."""
    parts: list[Samples] = [np.zeros(GAP_MS * SAMPLES_PER_MS, dtype=np.int16)]
    said: list[Said] = []
    at = GAP_MS
    for name in names:
        sound = loud_part(read_wav(clips / f"{name}.wav"))
        parts += [sound, np.zeros(GAP_MS * SAMPLES_PER_MS, dtype=np.int16)]
        length = len(sound) // SAMPLES_PER_MS
        said.append(Said(track, name, at, at + length, lines[name]))
        at += length + GAP_MS
    return np.concatenate(parts), said


def real_meeting(near: Path, session: str) -> tuple[Samples, list[Said], Samples, list[Said]]:
    """The two minutes from `MEETING_FROM_MS` of one session."""
    begin, end = MEETING_FROM_MS, MEETING_FROM_MS + MEETING_MS
    sounds: list[Samples] = []
    said: list[list[Said]] = []
    interval = re.compile(r'xmin = ([\d.]+)\s+xmax = ([\d.]+)\s+text = "([^"]*)"')
    for path in sorted((near / "audio_dir").glob(f"{session}_N_*.wav")):
        track = "system" if sounds else "mic"
        sounds.append(read_wav(path)[begin * SAMPLES_PER_MS : end * SAMPLES_PER_MS])
        grid = (near / "textgrid_dir" / f"{path.stem}.TextGrid").read_text("utf-8")
        marks = [(float(a) * 1000, float(b) * 1000, text) for a, b, text in interval.findall(grid)]
        said.append(
            [
                Said(track, path.stem[-4:], int(a) - begin, int(b) - begin, text)
                for a, b, text in marks
                if text and a >= begin and b <= end
            ]
        )
    others = np.sum([sound.astype(np.int32) for sound in sounds[1:]], axis=0)
    system = np.clip(others, -32768, 32767).astype(np.int16)
    rest = [one for others_said in said[1:] for one in others_said]
    return sounds[0], said[0], system, sorted(rest, key=lambda one: one.start_ms)


def speech_programs() -> list[int]:
    ask = "(Get-Process crispasr -ErrorAction Ignore).Id; exit 0"
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", ask], capture_output=True, text=True)
    return [int(pid) for pid in done.stdout.split()]


def memory(pid: int) -> str:
    ask = (
        f"$p = Get-Process -Id {pid};"
        "$g = (Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage').CounterSamples |"
        f" Where-Object InstanceName -like 'pid_{pid}_*' |"
        " Measure-Object CookedValue -Sum;"
        "'gpu {0:N0} MB, host private {1:N0} MB, working set {2:N0} MB' -f"
        " ($g.Sum / 1MB), ($p.PrivateMemorySize64 / 1MB), ($p.WorkingSet64 / 1MB)"
    )
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", ask], capture_output=True, text=True)
    return done.stdout.strip() or done.stderr[-300:]


def post(port: int, path: str) -> float:
    began = time.perf_counter()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=240)
    connection.request("POST", path)
    answer = connection.getresponse()
    if answer.status != 200:
        raise SystemExit(f"{path}: {answer.status} {answer.read()!r}")
    return time.perf_counter() - began


def start_backend(arguments: list[str]) -> tuple[subprocess.Popen[bytes], int]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    command = [sys.executable, "-m", "tests.live.live_app", str(port), *arguments]
    backend = subprocess.Popen(command)
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), 0.3).close()
            return backend, port
        except OSError:
            time.sleep(0.1)


def main() -> None:
    cache, clips, work = map(Path, sys.argv[1:4])
    lines: dict[str, str] = json.loads((clips / "lines.json").read_text("utf-8"))
    names = list(lines)
    crispasr = next((cache / "runtimes/crispasr-v0.8.49-win-cuda").rglob("crispasr.exe"))
    meeting = work / "m1"
    meeting.mkdir(parents=True)
    arguments = [
        str(work),
        str(crispasr),
        str(cache / MODELS[sys.argv[4]]),
        str(cache / "models/silero-vad-onnx-v6.2.3/silero_vad.onnx"),
    ]
    if len(sys.argv) > 5:
        mic, mic_said, system, system_said = real_meeting(Path(sys.argv[5]), sys.argv[6])
    else:
        mic, mic_said = timeline("mic", names * ROUNDS, clips, lines)
        system, system_said = timeline("system", names[::-1] * ROUNDS, clips, lines)
    before = gpu_used_mb()
    backend, port = start_backend(arguments)
    print(f"start took {post(port, '/api/live/m1/start'):.1f} s", flush=True)
    reader = Reader(port)
    reading = threading.Thread(target=reader.run)
    reading.start()

    step = STEP_MS * SAMPLES_PER_MS
    began = time.perf_counter()
    in_use = ""
    with (meeting / "mic.pcm").open("ab") as m, (meeting / "system.pcm").open("ab") as s:
        for number, at in enumerate(range(0, max(len(mic), len(system)), step), 1):
            time.sleep(max(0.0, began + number * STEP_MS / 1000 - time.perf_counter()))
            for file, sound in ((m, mic), (s, system)):
                file.write(sound[at : at + step].tobytes())
                file.flush()
            if at // SAMPLE_RATE == 60 and not in_use:
                in_use = "asking"
                threading.Thread(target=lambda: print(memory(speech_programs()[0]))).start()
    time.sleep(2)
    seconds = time.perf_counter() - began
    print(f"gpu of the whole card +{gpu_used_mb() - before} MB", flush=True)
    print(f"stop took {post(port, '/api/live/m1/stop'):.2f} s")
    print(f"after stop: programs {speech_programs()}, card +{gpu_used_mb() - before} MB")
    reading.join(10)
    report(mic_said + system_said, reader, began, seconds)

    post(port, "/api/live/m1/start")
    running = speech_programs()
    backend.kill()
    backend.wait()
    time.sleep(1)
    print(f"killed the backend while {running} ran: programs {speech_programs()} are left")


def last_end(ends: list[Heard]) -> int:
    return max(h.caption["end_ms"] for h in ends)


def summary(delays: list[float]) -> str:
    ordered = sorted(delays)
    return (
        f"n={len(ordered)}, p50 {statistics.median(ordered):.2f} s,"
        f" p90 {ordered[int(len(ordered) * 0.9)]:.2f} s,"
        f" range {ordered[0]:.2f} to {ordered[-1]:.2f} s"
    )


def report(said: list[Said], reader: Reader, began: float, seconds: float) -> None:
    finals = [h for h in reader.heard if h.caption["final"]]
    partials = len(reader.heard) - len(finals)
    delays: list[float] = []
    whole: list[float] = []
    first_words: list[float] = []
    wrong: list[float] = []
    for one in said:
        mine = [
            h
            for h in reader.heard
            if h.caption["track"] == one.track
            and h.caption["start_ms"] < one.end_ms
            and h.caption["end_ms"] > one.start_ms
        ]
        ends = [h for h in mine if h.caption["final"]]
        if not ends:
            print(f"MISSING {one.track} {one.name}")
            continue
        delays.append(ends[-1].at - began - one.end_ms / 1000)
        # The first caption, partial or final, that reaches the end of the sentence.
        full = next(h for h in mine if h.caption["end_ms"] >= min(one.end_ms, last_end(ends)) - 200)
        whole.append(full.at - began - one.end_ms / 1000)
        first_words.append(mine[0].at - began - one.start_ms / 1000)
        text = "".join(h.caption["text"] for h in ends)
        wrong.append(wrong_share(text, one.text))
        print(f"  {one.track:6} {one.name:4} {delays[-1]:.2f} s wrong {wrong[-1]:.0%} {text}")
    starts = {(h.caption["track"], h.caption["start_ms"]) for h in finals}
    paused: list[float] = []
    cut: list[float] = []
    for h in finals:
        if (h.caption["track"], h.caption["end_ms"]) in starts:
            cut.append(h.at - began - h.caption["end_ms"] / 1000)
        else:
            paused.append(h.at - began - (h.caption["end_ms"] - Rules().pad_ms) / 1000)
    print(f"end of sentence to its final caption: {summary(delays)}, of {len(said)} sentences")
    print(f"end of sentence to a caption that has all of it: {summary(whole)}")
    print(f"speech that ends in a pause, to its final caption: {summary(paused)}")
    if cut:
        print(f"speech cut because it is too long, to its final caption: {summary(cut)}")
    for track in ("mic", "system"):
        heard = "".join(
            h.caption["text"]
            for h in sorted(finals, key=lambda h: h.caption["start_ms"])
            if h.caption["track"] == track
        )
        spoken = "".join(one.text for one in said if one.track == track)
        print(f"{track}: wrong characters over the whole track {wrong_share(heard, spoken):.1%}")
    print(
        f"first words after {statistics.median(first_words):.2f} s (p50),"
        f" wrong characters {statistics.mean(wrong):.1%}, {len(finals)} finals,"
        f" {partials} partials in {seconds:.0f} s, stream ended with '{reader.ended}'"
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    main()
