"""Tune on one set of AISHELL-4 speakers, score on the others, and print the tables.

python report.py [--engines nemotron campplus-zh ...] [--base aishell4-cut] [--only ID...]

`--base` names the corpus that is split into tuning and test rooms. Meetings without a result are
left out, so give `--only` when engines are compared.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable, Sequence
from functools import cache
from typing import Any

import numpy as np
from common import (
    RUNS,
    SAMPLE_RATE,
    WORK,
    Der,
    Meeting,
    Turn,
    load_meetings,
    score_der,
    turn_corrections,
)
from infer import result_path

TUNE_GROUPS = ("S_R003", "M_R003")
"""Rooms used for tuning, with 5 and 6 people. L_R003 (6), L_R004 (7) and S_R004 (5) stay unseen."""
SCORINGS = [(250, True), (250, False), (0, True), (0, False)]
PER_HOUR = ("lines", "reassign", "reassign over 1 s", "split")
Settings = dict[str, Any]
Diarize = Callable[[Meeting, int | None, Settings], list[Turn]]


@cache
def _arrays(engine: str, corpus: str, name: str) -> dict[str, np.ndarray[Any, Any]]:
    with np.load(result_path(engine, corpus, name)) as data:
        return dict(data)


def nemotron(meeting: Meeting, count: int | None, settings: Settings) -> list[Turn]:
    from nemotron import turns_from

    raw = _arrays("nemotron", meeting.corpus, meeting.id)["probs"]
    probs = np.divide(raw, 255, dtype=np.float32)
    return turns_from(probs, speaker_count=count, **settings)


def clustered(engine: str) -> Diarize:
    def run(meeting: Meeting, count: int | None, settings: Settings) -> list[Turn]:
        from clustering import Local, Voices, diarize

        labels = _arrays("segment", meeting.corpus, meeting.id)["labels"]
        raw = _arrays(engine, meeting.corpus, meeting.id)
        voices = Voices(raw["pairs"], raw["clean"], raw["vectors"])
        local = Local(labels, SAMPLE_RATE, meeting.duration * 16)
        return diarize(local, voices, speaker_count=count, **settings)

    return run


def diarizer(engine: str) -> Diarize:
    return nemotron if engine == "nemotron" else clustered(engine)


def grid(engine: str) -> list[Settings]:
    if engine == "nemotron":
        return [
            {"threshold": t, "min_on": on, "min_off": off, "min_total": total}
            for t in (0.3, 0.4, 0.5, 0.6)
            for on, off in ((0, 0), (200, 300), (250, 500))
            for total in (0, 5000, 15000)
        ]
    return [{"threshold": round(0.4 + 0.05 * i, 2)} for i in range(13)]


def pooled(
    run: Diarize,
    meetings: Sequence[Meeting],
    given: bool,
    settings: Settings,
    collar: int,
    overlap: bool,
) -> tuple[Der, list[tuple[int, int]]]:
    total = Der()
    counts: list[tuple[int, int]] = []
    for meeting in meetings:
        true = len(meeting.speakers)
        turns = run(meeting, true if given else None, settings)
        der, _ = score_der(meeting.turns, turns, meeting.duration, collar=collar, overlap=overlap)
        total += der
        counts.append((true, len({t.speaker for t in turns})))
    return total, counts


def tune(run: Diarize, engine: str, meetings: Sequence[Meeting], given: bool) -> Settings:
    def loss(settings: Settings) -> tuple[float, int]:
        der, counts = pooled(run, meetings, given, settings, 0, True)
        return round(der.rate, 5), sum(abs(a - b) for a, b in counts)

    return min(grid(engine), key=loss)


def table(engine: str, base: str, corpora: Sequence[str], only: Sequence[str]) -> dict[str, Any]:
    run = diarizer(engine)
    aishell = [
        m
        for m in load_meetings(base)
        if result_path(engine, base, m.id).exists() and (not only or m.id in only)
    ]
    seen = [m for m in aishell if m.id.startswith(TUNE_GROUPS)]
    unseen = [m for m in aishell if not m.id.startswith(TUNE_GROUPS)]
    sets = {f"{base}-tune": seen, f"{base}-test": unseen}
    sets |= {corpus: load_meetings(corpus) for corpus in corpora}
    result: dict[str, Any] = {}
    for given in (True, False):
        settings = tune(run, engine, seen, given)
        label = "given" if given else "estimated"
        print(f"\n## {engine}, count {label}, settings {settings}")
        for name, meetings in sets.items():
            meetings = [m for m in meetings if result_path(engine, m.corpus, m.id).exists()]
            if not meetings:
                continue
            row: dict[str, Any] = {}
            for collar, overlap in SCORINGS:
                der, counts = pooled(run, meetings, given, settings, collar, overlap)
                key = f"collar {collar} {'with' if overlap else 'without'} overlap"
                row[key] = {k: round(v, 1) for k, v in der.percent().items()}
                row["counts"] = counts
                print(
                    f"{name:16} n={len(meetings):2} {key:28}",
                    *(f"{v:5.1f}" for v in row[key].values()),
                )
            work: list[tuple[int, int, int, int]] = []
            for meeting in meetings:
                turns = run(meeting, len(meeting.speakers) if given else None, settings)
                _, names = score_der(meeting.turns, turns, meeting.duration, collar=0, overlap=True)
                work.append(turn_corrections(meeting.turns, turns, names, meeting.duration))
            hours = sum(m.duration for m in meetings) / 3_600_000
            sums = [round(sum(part) / hours) for part in zip(*work, strict=True)]
            row["per_hour"] = dict(zip(PER_HOUR, sums, strict=True))
            row["corrections"] = {m.id: w for m, w in zip(meetings, work, strict=True)}
            print(f"{name:16} per hour: {row['per_hour']}")
            tally = Counter(row["counts"])
            print(f"{name:16} (true, found): {dict(sorted(tally.items()))}")
            result[f"{name} {label}"] = {"settings": settings, **row}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engines", nargs="+", default=["nemotron"])
    parser.add_argument("--corpora", nargs="*", default=["ali-far", "ali-near", "ali-gated"])
    parser.add_argument("--base", default="aishell4")
    parser.add_argument("--only", nargs="*", default=[])
    options = parser.parse_args()
    for engine in options.engines:
        result = table(engine, options.base, options.corpora, options.only)
        target = (
            WORK / "diar" / "results" / f"{engine}-{options.base}{len(options.only) or ''}.json"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(result, indent=1), encoding="utf-8")
        seconds = [
            (float(np.load(p)["seconds"]), p) for p in sorted((RUNS / engine).rglob("*.npz"))
        ]
        print(f"{engine}: {len(seconds)} results, {sum(s for s, _ in seconds):.0f} s of inference")


if __name__ == "__main__":
    main()
