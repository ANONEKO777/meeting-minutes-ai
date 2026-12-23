"""Recognise the meetings the way the app does: its own level, VAD, pieces, engine and aligner.

    PYTHONPATH=. sh scripts/m0/asr/run.sh 1.5 app.py alimeeting app-q8

The inputs are at the level they were recorded with, not raised as `prepare.py` does. `--raised`
finds the speech in the same way but gives the recogniser the raised ones. The result is a run like
those of `recognise.py`, one segment for each clause the app would show, so `report.py` scores both
the same way. A call does `--at-once` inputs.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

from common import (
    MORE,
    RUNS,
    WORK,
    Heard,
    input_wav,
    load_heard,
    load_windows,
    read_json,
    save_run,
)
from engines import ALIGNER, CRISPASR, QWEN3_ASR, WHISPER, WHISPER_TURBO, gpu_now
from level import recorded_wav

from backend.core.model import Track
from backend.core.vad import SileroVad
from backend.engines.crispasr import CrispAsr
from backend.engines.program import SpeechProgram
from backend.engines.whispercpp import WhisperCpp

SILERO = QWEN3_ASR.parents[1] / "silero-vad-onnx-v6.2.3" / "silero_vad.onnx"
Q4 = WORK / "models"
ENGINES: dict[str, SpeechProgram] = {
    "app-whisper": WhisperCpp(WHISPER, WHISPER_TURBO),
    "app-q8": CrispAsr(CRISPASR, QWEN3_ASR, ALIGNER),
    "app-q4": CrispAsr(CRISPASR, Q4 / "qwen3-asr-1.7b-q4_k.gguf", ALIGNER),
    "app-q4i": CrispAsr(CRISPASR, Q4 / "new" / "qwen3-asr-1.7b-q4_k-imatrix.gguf", ALIGNER),
}


@dataclass(slots=True)
class Card:
    """The most memory of the graphics card in use, above what was in use before."""

    before: int
    peak: int = 0
    stop: bool = False

    def watch(self) -> None:
        while not self.stop:
            self.peak = max(self.peak, gpu_now()[0] - self.before)
            time.sleep(0.1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus")
    parser.add_argument("engine", choices=ENGINES)
    parser.add_argument("--raised", action="store_true")
    parser.add_argument("--at-once", type=int, default=4)
    parser.add_argument("--left", action="store_true")
    options = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    name = f"{options.corpus}-{options.engine}" + ("-raised" if options.raised else "")
    path = RUNS / f"{name}.json"
    heard: dict[str, list[Heard]] = load_heard(name) if path.exists() else {}
    costs: list[Any] = read_json(path)["costs"] if path.exists() else []
    windows = load_windows([options.corpus])
    left = [(w, k) for w in windows for k in w.kinds if f"{w.id}.{k}" not in heard]
    if options.left or not left:
        return MORE if left else 0
    engine = ENGINES[options.engine]
    cancel = threading.Event()
    for window, kind in left[: options.at_once]:
        wav = recorded_wav(window, kind)
        spans = SileroVad(SILERO).speech(wav, progress=lambda _: None, cancel=cancel)
        if options.raised:
            wav = input_wav(window, kind)
        card = Card(gpu_now()[0])
        watcher = threading.Thread(target=card.watch)
        watcher.start()
        began = time.perf_counter()
        said = engine.transcribe(
            wav, spans, Track.MIX, terms=(), progress=lambda _: None, cancel=cancel
        )
        took = time.perf_counter() - began
        card.stop = True
        watcher.join()
        key = f"{window.id}.{kind}"
        heard[key] = [Heard(s.start_ms, s.end_ms, s.text, ()) for s in said]
        costs.append({"input": key, "wall_s": took, "gpu_mib": card.peak})
        save_run(name, {"config": options.engine, "costs": costs}, heard)
        print(f"{name} {key}: {took:.0f} s, card +{card.peak} MiB, {len(said)} clauses", flush=True)
    return MORE if len(left) > options.at_once else 0


if __name__ == "__main__":
    sys.exit(main())
