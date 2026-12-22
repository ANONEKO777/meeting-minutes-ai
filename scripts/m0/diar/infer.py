"""Run one diarizer over prepared meetings and keep the raw result, before any threshold.

python scripts/model_slot.py --need-gb 3 -- <python> infer.py nemotron|segment|<embedding> CORPUS...

Results go to `<work>/diar/runs/<engine>/<corpus>/<id>.npz` with the seconds each took. Finished
meetings are skipped. After `--budget-s` no new meeting starts, so others get the model slot, and
the exit code is 3.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np
from common import RUNS, Audio, load_meetings, read_wav


def result_path(engine: str, corpus: str, name: str) -> Path:
    return RUNS / engine / corpus / f"{name}.npz"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine")
    parser.add_argument("corpora", nargs="+")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--budget-s", type=float, default=600)
    parser.add_argument("--only", nargs="*", help="meeting ids")
    options = parser.parse_args()
    engine: str = options.engine
    began = time.monotonic()

    session = None
    for corpus in options.corpora:
        for meeting in load_meetings(corpus):
            target = result_path(engine, corpus, meeting.id)
            if target.exists() or (options.only and meeting.id not in options.only):
                continue
            if time.monotonic() - began > options.budget_s:
                print("budget used", flush=True)
                return 3
            audio: Audio = read_wav(meeting.wav)
            started = time.perf_counter()
            if engine == "nemotron":
                from nemotron import open_session, speaker_probabilities

                session = session or open_session(threads=options.threads)
                started = time.perf_counter()
                probs = speaker_probabilities(audio, session)
                arrays = {"probs": (probs * 255).round().astype(np.uint8)}
            elif engine == "segment":
                from clustering import segment

                arrays = {"labels": segment(audio, threads=options.threads).labels}
            else:
                from clustering import SAMPLE_RATE, Local, embed

                labels = np.load(result_path("segment", corpus, meeting.id))["labels"]
                voices = embed(
                    audio, Local(labels, SAMPLE_RATE, len(audio)), engine, threads=options.threads
                )
                arrays = {
                    "pairs": voices.pairs,
                    "clean": voices.clean,
                    "vectors": voices.vectors,
                }
            seconds = time.perf_counter() - started
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(".partial.npz")
            np.savez_compressed(partial, allow_pickle=False, seconds=np.array(seconds), **arrays)
            partial.replace(target)
            rtf = seconds * 16000 / len(audio)
            print(engine, corpus, meeting.id, f"{seconds:.1f}s RTF {rtf:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
