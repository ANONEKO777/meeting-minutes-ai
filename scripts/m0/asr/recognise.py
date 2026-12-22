"""Recognise every window with one configuration and keep the text and its times.

    sh scripts/m0/asr/run.sh 2.7 alimeeting qwen
    sh scripts/m0/asr/run.sh 0.7 synthetic whisper --terms own

A call does one input, keeps it and says whether more are left, so no run holds the model slot
for long and a stopped one goes on where it was.

`--terms own` gives the engine the meeting's own term list in Simplified characters, `own-tw` the
same in Traditional ones, and `other` the list of another meeting, which shows what a wrong list
does. `terms.py` makes the lists.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from chunks import PLANS, Chunk, speech_probs
from common import (
    MORE,
    OUT,
    RUNS,
    TERMS,
    Heard,
    Window,
    input_wav,
    load_heard,
    load_windows,
    read_json,
    read_wav,
    save_run,
    write_wav,
)
from engines import CONFIGS, command, parse, run
from normal import convert


def cut(window: Window, kind: str, plan: str, folder: Path) -> list[tuple[str, Chunk]]:
    wav = input_wav(window, kind)
    samples = read_wav(wav)
    pieces: list[tuple[str, Chunk]] = []
    for start, end in PLANS[plan](speech_probs(wav), len(samples) // 16):
        name = f"{window.id}.{kind}.{len(pieces):03d}"
        write_wav(folder / f"{name}.wav", samples[start * 16 : end * 16])
        pieces.append((name, (start, end)))
    return pieces


def terms_of(windows: list[Window], window: Window, whose: str | None) -> str | None:
    if whose is None:
        return None
    lists: dict[str, list[str]] = read_json(TERMS)
    ids = [w.id for w in windows]
    index = ids.index(window.id) + (whose == "other")
    joined = "、".join(lists[ids[index % len(ids)]])
    return convert(joined, "s2tw" if whose == "own-tw" else "t2s")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus")
    parser.add_argument("config", choices=CONFIGS)
    parser.add_argument("--terms", choices=("own", "own-tw", "other"))
    parser.add_argument("--at-once", type=int, default=1, help="inputs in one call")
    parser.add_argument("--left", action="store_true", help="only say whether inputs are left")
    options = parser.parse_args()
    config = CONFIGS[options.config]
    windows = load_windows([options.corpus])
    name = f"{options.corpus}-{options.config}" + (f"+{options.terms}" if options.terms else "")
    path = RUNS / f"{name}.json"

    heard: dict[str, list[Heard]] = load_heard(name) if path.exists() else {}
    kept: dict[str, Any] = read_json(path) if path.exists() else {"audio_ms": 0, "costs": []}
    left = [(w, k) for w in windows for k in w.kinds if f"{w.id}.{k}" not in heard]
    if options.left or not left:
        return MORE if left else 0
    now = left[: options.at_once]
    # One program for each term list, and one for all the inputs when there is none.
    groups = [[item] for item in now] if options.terms else [now]
    with tempfile.TemporaryDirectory(prefix="run-", dir=OUT) as raw_folder:
        folder = Path(raw_folder)
        for group in groups:
            pieces = [
                (f"{w.id}.{k}", piece, chunk)
                for w, k in group
                for piece, chunk in cut(w, k, config.plan, folder)
            ]
            terms = terms_of(windows, group[0][0], options.terms)
            cost = run(command(config, [piece for _, piece, _ in pieces], terms), folder)
            for key, piece, (start, end) in pieces:
                heard.setdefault(key, []).extend(parse(folder / f"{piece}.json", start))
                kept["audio_ms"] += end - start
            kept["costs"].append(asdict(cost))
            print(
                f"{name}: {len(pieces)} chunks in {cost.wall_s:.0f} s, host memory "
                f"{cost.host_mean_mib:.0f} MiB on average, {cost.host_peak_mib:.0f} at most, "
                f"{cost.host_high_s:.0f} s over what was asked"
            )
            if cost.complaints:
                print("  ", cost.complaints)
    save_run(name, {"config": options.config, **kept}, heard)
    return MORE if len(left) > len(now) else 0


if __name__ == "__main__":
    sys.exit(main())
