"""A stand-in for a speech program, started as a real process with the same command line."""

from __future__ import annotations

import json
import sys
import time
import wave
from pathlib import Path

NAMES = ("C++", "Grafana", "Kubernetes", "PostgreSQL", "云杉模组", "台积电", "钟雅筑", "青鸟计划")


def text_of(mode: str, ms: int) -> str:
    match mode:
        case "clauses":
            return "先用 Docker 試，好嗎"
        case "other-words" | "no-times":
            return "先用試試"
        case "loops":
            return "對" * 500 if ms > 15_000 else "對"
        case "recites":
            return "，".join(NAMES if ms > 2500 else NAMES[-4:-1]) + "，" + NAMES[-1][:2]
        case "always-loops":
            return "對" * 500
        case _:
            return "软件项目。"


def align(mode: str, args: list[str]) -> int:
    """Each line of text starts where its piece does, four seconds after the one before."""
    if mode in ("no-times", "loops", "always-loops", "recites"):
        return 10
    said = Path(args[args.index("--text-file") + 1]).read_text("utf-8")
    words: list[dict[str, object]] = []
    for number, line in enumerate(said.splitlines()):
        letters = [c for c in ("別的" if mode == "other-words" else line) if not c.isspace()]
        for index, letter in enumerate(letters):
            start = 4 * number + index / 10 + (index == len(letters) - 1)
            words.append({"word": letter, "start": round(start, 2), "end": round(start + 0.1, 2)})
    output = Path(args[args.index("--align-output") + 1])
    output.write_text(json.dumps(words, ensure_ascii=False), "utf-8")
    return 0


def main(args: list[str]) -> int:
    mode = args[0]
    if "--align-only" in args:
        return align(mode, args)
    outputs = [args[i + 1] for i, arg in enumerate(args) if arg == "-of"]
    inputs = [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]
    if mode == "crash":
        print("out of memory", file=sys.stderr)
        return 3
    for source, output in zip(inputs, outputs, strict=True):
        with wave.open(source, "rb") as reader:
            ms = reader.getnframes() * 1000 // reader.getframerate()
        if mode == "hang":
            Path(args[1]).write_text("started", "utf-8")
            time.sleep(60)
        item = {"offsets": {"from": 0, "to": ms + 5000}, "text": text_of(mode, ms)}
        text = json.dumps({"transcription": [item]}, ensure_ascii=False)
        Path(f"{output}.json").write_text(text, "utf-8")
        print("file done", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
