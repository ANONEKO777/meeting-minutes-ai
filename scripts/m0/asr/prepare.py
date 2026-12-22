"""Cut the same stretch out of every meeting and write the inputs and the reference.

    uv run python scripts/m0/asr/prepare.py alimeeting aishell4

The rule, the same for every meeting: the ten minutes that start at 5:00. Each edge moves forward
to the first moment when nobody speaks for 200 ms, so no reference utterance is cut. A meeting
that is too short gives its last ten minutes. AliMeeting gives two inputs: `far` is channel 1 of
the table array, `mix` is the sum of all headsets, scaled down only when the sum would clip.
AISHELL-4 gives every other meeting of its test set in order of name, and only `far`, because it
has no headsets. Every input is raised by one gain until its loud frames (95th percentile) reach
-20 dBFS: without that, silero-vad misses most of a quiet table recording. A louder input is left
alone.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from common import SAMPLE_RATE, WORK, Said, Samples, Window, input_wav, save_window, write_wav

START_MS, LENGTH_MS, QUIET_MS = 300_000, 600_000, 200
_TIER = re.compile(r'class = "IntervalTier"\s+name = "([^"]*)"(.*?)(?=item \[\d+\]:|\Z)', re.S)
_INTERVAL = re.compile(r'xmin = ([\d.]+)\s+xmax = ([\d.]+)\s+text = "((?:[^"]|"")*)"')
_MARK = re.compile(r"<[^>]*>|\[[^\]]*\]")


def read_textgrid(path: Path, speaker: str | None = None) -> list[Said]:
    raw = path.read_bytes()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8")
    said: list[Said] = []
    for name, body in _TIER.findall(text):
        for start, end, words in _INTERVAL.findall(body):
            spoken = _MARK.sub("", words).strip()
            if spoken:
                said.append(
                    Said(
                        speaker or name,
                        round(float(start) * 1000),
                        round(float(end) * 1000),
                        spoken,
                    )
                )
    return sorted(said, key=lambda s: (s.start_ms, s.end_ms, s.speaker))


def quiet_from(said: list[Said], position: int) -> int:
    for item in said:
        if item.end_ms <= position:
            continue
        if item.start_ms >= position + QUIET_MS:
            break
        position = max(position, item.end_ms)
    return position


def decode(path: Path, start_ms: int, end_ms: int) -> Samples:
    command = ["ffmpeg", "-v", "error", "-ss", f"{start_ms / 1000}", "-i", str(path)]
    command += ["-t", f"{(end_ms - start_ms) / 1000}", "-af", "pan=mono|c0=c0"]
    command += ["-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(command, capture_output=True, check=True).stdout, "<i2")


def levelled(samples: Samples) -> Samples:
    frames = samples[: len(samples) // 512 * 512].astype(np.float64).reshape(-1, 512)
    loud = float(np.percentile(np.sqrt((frames**2).mean(axis=1)), 95)) / 32768
    raised = samples * max(1.0, 0.1 / max(loud, 1e-4))
    return np.clip(raised, -32000, 32000).astype(np.int16)


def cut(name: str, corpus: str, said: list[Said], far: Path, headsets: list[Path]) -> Window:
    last = max(s.end_ms for s in said)
    start = quiet_from(said, max(0, min(START_MS, last - LENGTH_MS)))
    end = quiet_from(said, start + LENGTH_MS)
    inside = [s for s in said if s.start_ms >= start and s.end_ms <= end]
    window = Window(
        name,
        corpus,
        ("far", "mix") if headsets else ("far",),
        start,
        end - start,
        tuple(Said(s.speaker, s.start_ms - start, s.end_ms - start, s.text) for s in inside),
    )
    write_wav(input_wav(window, "far"), levelled(decode(far, start, end)))
    if headsets:
        tracks = [decode(path, start, end).astype(np.int32) for path in headsets]
        length = min(len(t) for t in tracks)
        total = np.sum([t[:length] for t in tracks], axis=0)
        peak = int(np.abs(total).max())
        scaled = (total * min(1.0, 32000 / peak)).astype(np.int16)
        write_wav(input_wav(window, "mix"), levelled(scaled))
    save_window(window)
    return window


def alimeeting(root: Path) -> list[Window]:
    windows: list[Window] = []
    for far in sorted(root.rglob("Eval_Ali_far/audio_dir/*.wav")):
        session = "_".join(far.stem.split("_")[:2])
        grids = root.rglob(f"Eval_Ali_near/textgrid_dir/{session}*.TextGrid")
        headsets = sorted(root.rglob(f"Eval_Ali_near/audio_dir/{session}*.wav"))
        said = [s for g in sorted(grids) for s in read_textgrid(g, g.stem.split("_")[-1])]
        said.sort(key=lambda s: (s.start_ms, s.end_ms, s.speaker))
        windows.append(cut(session, "alimeeting", said, far, headsets))
    return windows


def aishell4(root: Path) -> list[Window]:
    windows: list[Window] = []
    for grid in sorted(root.rglob("TextGrid/*.TextGrid"))[::2]:
        audio = next(root.rglob(f"wav/{grid.stem}.*"))
        windows.append(cut(grid.stem, "aishell4", read_textgrid(grid), audio, []))
    return windows


def main() -> int:
    readers = {"alimeeting": alimeeting, "aishell4": aishell4}
    for corpus in sys.argv[1:]:
        for w in readers[corpus](WORK / "data" / corpus):
            speakers = len({s.speaker for s in w.said})
            spoken = sum(s.end_ms - s.start_ms for s in w.said) / 1000
            print(
                f"{w.id} start {w.session_start_ms / 1000:.1f}s length {w.duration_ms / 1000:.1f}s "
                f"speakers {speakers} utterances {len(w.said)} speech {spoken:.0f}s"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
