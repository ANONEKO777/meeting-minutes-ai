"""Recognise every window with one configuration and keep the text and its times.

    sh scripts/m0/asr/run.sh 1.0 recognise.py alimeeting qwen
    sh scripts/m0/asr/run.sh 0.7 recognise.py synthetic whisper-served --terms own

A call does four inputs, about three minutes, keeps them and says whether more are left, so no run
holds the model slot for long. The engines write each chunk's JSON as soon as it is done, and those
files stay in `partial/` until the call is complete, so a stopped call goes on at the chunk where
it was.

`--terms own` gives the engine the meeting's own term list in Simplified characters, `own-tw` the
same in Traditional ones, and `other` the list of another meeting, which shows what a wrong list
does. `terms.py` makes the lists.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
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


def is_whole(path: Path) -> bool:
    """Whether an engine finished this file. A stopped one can leave half a JSON behind."""
    try:
        json.loads(path.read_bytes().decode("utf-8", errors="replace"))
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus")
    parser.add_argument("config", choices=CONFIGS)
    parser.add_argument("--terms", choices=("own", "own-tw", "other"))
    parser.add_argument("--at-once", type=int, default=4, help="inputs in one call")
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
    folder = OUT / "partial" / name
    folder.mkdir(parents=True, exist_ok=True)
    for group in groups:
        pieces = [
            (f"{w.id}.{k}", piece, chunk)
            for w, k in group
            for piece, chunk in cut(w, k, config.plan, folder)
        ]
        missing = [piece for _, piece, _ in pieces if not is_whole(folder / f"{piece}.json")]
        if missing:
            terms = terms_of(windows, group[0][0], options.terms)
            cost = run(command(config, missing, terms), folder, cap_host=not config.cpu)
            kept["costs"].append(asdict(cost))
            print(
                f"{name}: {len(missing)} of {len(pieces)} chunks in {cost.wall_s:.0f} s, host "
                f"memory {cost.host_mean_mib:.0f} MiB on average, {cost.host_peak_mib:.0f} at most"
            )
            if cost.complaints:
                print("  ", cost.complaints)
        for key, piece, (start, end) in pieces:
            heard.setdefault(key, []).extend(parse(folder / f"{piece}.json", start))
            kept["audio_ms"] += end - start
    if config.aligner and not any(item.words for items in heard.values() for item in items):
        raise RuntimeError("the aligner gave no word times at all")
    save_run(name, {"config": options.config, **kept}, heard)
    shutil.rmtree(folder)
    return MORE if len(left) > len(now) else 0


if __name__ == "__main__":
    sys.exit(main())
