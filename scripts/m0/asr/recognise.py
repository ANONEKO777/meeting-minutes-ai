"""Recognise every window with one configuration and keep the text and its times.

    python scripts/model_slot.py --need-gb 6 -- uv run python scripts/m0/asr/recognise.py qwen
    ... recognise.py qwen --terms own --corpora alimeeting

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

from chunks import PLANS, Chunk, speech_probs
from common import (
    OUT,
    TERMS,
    Heard,
    Window,
    input_wav,
    load_windows,
    read_json,
    read_wav,
    save_run,
    write_wav,
)
from engines import CONFIGS, command, parse, run
from normal import convert

PER_CALL = 700


def cut(windows: list[Window], plan: str, folder: Path) -> list[tuple[str, str, Chunk]]:
    pieces: list[tuple[str, str, Chunk]] = []
    for window in windows:
        for kind in window.kinds:
            wav = input_wav(window, kind)
            samples = read_wav(wav)
            for start, end in PLANS[plan](speech_probs(wav), len(samples) // 16):
                name = f"c{len(pieces):04d}"
                write_wav(folder / f"{name}.wav", samples[start * 16 : end * 16])
                pieces.append((f"{window.id}.{kind}", name, (start, end)))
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
    parser.add_argument("config", choices=CONFIGS)
    parser.add_argument("--corpora", nargs="*", default=[])
    parser.add_argument("--terms", choices=("own", "own-tw", "other"))
    parser.add_argument("--name")
    options = parser.parse_args()
    config = CONFIGS[options.config]
    windows = load_windows(options.corpora)
    name = options.name or options.config + (f"+{options.terms}" if options.terms else "")

    OUT.mkdir(parents=True, exist_ok=True)
    heard: dict[str, list[Heard]] = {}
    costs: list[dict[str, object]] = []
    audio_ms = 0
    with tempfile.TemporaryDirectory(prefix="run-", dir=OUT) as raw_folder:
        folder = Path(raw_folder)
        pieces = cut(windows, config.plan, folder)
        audio_ms = sum(end - start for _, _, (start, end) in pieces)
        groups: list[tuple[str | None, list[tuple[str, str, Chunk]]]] = [(None, pieces)]
        if options.terms:
            groups = [
                (
                    terms_of(windows, w, options.terms),
                    [p for p in pieces if p[0].rsplit(".", 1)[0] == w.id],
                )
                for w in windows
            ]
        for terms, group in groups:
            for i in range(0, len(group), PER_CALL):
                batch = group[i : i + PER_CALL]
                cost = run(command(config, [n for _, n, _ in batch], terms), folder)
                costs.append(asdict(cost))
                for key, piece, (start, _) in batch:
                    heard.setdefault(key, []).extend(parse(folder / f"{piece}.json", start))
    wall = sum(float(str(c["wall_s"])) for c in costs)
    save_run(name, {"config": options.config, "audio_ms": audio_ms, "costs": costs}, heard)
    print(f"{name}: {len(pieces)} chunks, {audio_ms / 1000:.0f} s sent, {wall:.1f} s wall")
    for cost in costs:
        if cost["complaints"]:
            print("  ", cost["complaints"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
