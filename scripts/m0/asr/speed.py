"""Speed and memory: the same ten minutes, every configuration in turn, five rounds.

    python scripts/model_slot.py --need-gb 6 -- uv run python scripts/m0/asr/speed.py \\
        whisper qwen qwen-align
    ... speed.py --rounds 1 --minutes 2 whisper-cpu qwen-cpu

The order turns by one place each round, so no configuration always runs first. `load` is the
wall time for the first chunk alone: starting the program and loading the model.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
from pathlib import Path

from chunks import PLANS, speech_probs
from common import OUT, RUNS, input_wav, load_windows, read_wav, write_json, write_wav
from engines import CONFIGS, Cost, command, parse, run


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("configs", nargs="+", choices=CONFIGS)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--out", default="speed")
    options = parser.parse_args()
    window = load_windows()[0]
    wav = input_wav(window, "far")
    samples = read_wav(wav)[: round(options.minutes * 60 * 16000)]
    seconds = len(samples) / 16000
    costs: dict[str, list[Cost]] = {name: [] for name in options.configs}
    loads: dict[str, float] = {}
    chars: dict[str, set[int]] = {name: set() for name in options.configs}
    with tempfile.TemporaryDirectory(prefix="speed-", dir=OUT) as raw_folder:
        folder = Path(raw_folder)
        cut = folder / "input.wav"
        write_wav(cut, samples)
        probs = speech_probs(cut)
        names: dict[str, list[str]] = {}
        for plan in {CONFIGS[name].plan for name in options.configs}:
            names[plan] = []
            for i, (start, end) in enumerate(PLANS[plan](probs, len(samples) // 16)):
                write_wav(folder / f"{plan}{i:04d}.wav", samples[start * 16 : end * 16])
                names[plan].append(f"{plan}{i:04d}")
        for turn in range(options.rounds):
            order = options.configs[turn % len(options.configs) :]
            for name in order + options.configs[: turn % len(options.configs)]:
                chunks = names[CONFIGS[name].plan]
                for chunk in chunks:
                    (folder / f"{chunk}.json").unlink(missing_ok=True)
                costs[name].append(run(command(CONFIGS[name], chunks, None), folder))
                heard = [h for chunk in chunks for h in parse(folder / f"{chunk}.json", 0)]
                chars[name].add(sum(len(h.text) for h in heard))
        for name in options.configs:
            first = names[CONFIGS[name].plan][:1]
            loads[name] = run(command(CONFIGS[name], first, None), folder).wall_s
    print(
        f"{seconds:.0f} s of audio, {options.rounds} rounds\n"
        "| run | RTF median (range) | wall s | first chunk alone s | GPU over baseline MiB | "
        "host peak MiB | GPU load | characters |"
    )
    print("|" + " --- |" * 8)
    for name, runs in costs.items():
        walls = [c.wall_s for c in runs]
        rtf = [w / seconds for w in walls]
        print(
            f"| {name} | {statistics.median(rtf):.4f} ({min(rtf):.4f} to {max(rtf):.4f}) | "
            f"{statistics.median(walls):.1f} | {loads[name]:.1f} | "
            f"{statistics.median(c.gpu_peak_mib - c.gpu_baseline_mib for c in runs):.0f} | "
            f"{max(c.host_peak_mib for c in runs):.0f} | "
            f"{statistics.median(c.gpu_load_pct for c in runs):.0f}% | {sorted(chars[name])} |"
        )
    write_json(
        RUNS / f"{options.out}.json",
        {
            n: [[c.wall_s, c.host_peak_mib, c.gpu_peak_mib, c.gpu_baseline_mib] for c in r]
            for n, r in costs.items()
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
