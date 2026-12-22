"""A stand-in for a speech program, started as a real process with the same command line."""

from __future__ import annotations

import json
import sys
import time
import wave
from pathlib import Path


def main(args: list[str]) -> int:
    mode = args[0]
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
        item = {"offsets": {"from": 0, "to": ms + 5000}, "text": "软件项目。"}
        text = json.dumps({"transcription": [item]}, ensure_ascii=False)
        Path(f"{output}.json").write_text(text, "utf-8")
        print("file done", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
