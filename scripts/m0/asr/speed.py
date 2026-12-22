"""Speed and memory: one round over the same audio, every configuration once.

    python scripts/model_slot.py --need-gb 2.7 -- \\
        uv run python scripts/m0/asr/speed.py whisper qwen qwen-align

Each call adds a round to `speed.json` until there are `--rounds`, and starts one configuration
later than the call before, so none always runs first. Loading the model counts. `--left` says
with exit code 10 that rounds are missing, and measures nothing.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from chunks import PLANS, speech_probs
from common import MORE, OUT, RUNS, input_wav, load_windows, read_json, read_wav, write_json
from common import write_wav as save_wav
from engines import CONFIGS, command, parse, run

SPEED = RUNS / "speed.json"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("configs", nargs="+", choices=CONFIGS)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--left", action="store_true")
    options = parser.parse_args()
    kept: dict[str, list[dict[str, Any]]] = read_json(SPEED) if SPEED.exists() else {}
    configs: list[str] = options.configs
    turn = min(len(kept.get(name, [])) for name in configs)
    if options.left or turn >= options.rounds:
        return MORE if turn < options.rounds else 0
    samples = read_wav(input_wav(load_windows(["alimeeting"])[0], "far"))
    samples = samples[: round(options.minutes * 60 * 16000)]
    with tempfile.TemporaryDirectory(prefix="speed-", dir=OUT) as raw_folder:
        folder = Path(raw_folder)
        save_wav(folder / "input.wav", samples)
        probs = speech_probs(folder / "input.wav")
        for name in configs[turn % len(configs) :] + configs[: turn % len(configs)]:
            if len(kept.get(name, [])) > turn:
                continue
            pieces: list[str] = []
            for i, (start, end) in enumerate(PLANS[CONFIGS[name].plan](probs, len(samples) // 16)):
                pieces.append(f"{name}{i:04d}")
                save_wav(folder / f"{pieces[-1]}.wav", samples[start * 16 : end * 16])
            cost = run(command(CONFIGS[name], pieces, None), folder, cap_host=not CONFIGS[name].cpu)
            chars = sum(len(h.text) for p in pieces for h in parse(folder / f"{p}.json", 0))
            if not chars:
                raise RuntimeError(f"{name} wrote no text")
            entry = {**asdict(cost), "audio_s": len(samples) / 16000, "chars": chars}
            kept.setdefault(name, []).append(entry)
            write_json(SPEED, kept)
            print(f"{name}: round {turn + 1}, {cost.wall_s:.1f} s, {chars} characters")
    return MORE if turn + 1 < options.rounds else 0


if __name__ == "__main__":
    sys.exit(main())
