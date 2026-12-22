"""Cancel a real run in the middle of a request, and see how long the program takes to be gone.

python scripts/model_slot.py --need-gb 1.7 -- uv run python -m tests.minutes.eval.cancel \
    <llama-server> <model>
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

from backend.core.ports import Cancelled
from backend.llm.server import LlamaSetup
from backend.minutes.writer import LlamaMinutesWriter
from tests.minutes.eval.meetings import load

log = Path(".work/minutes-eval/cancel.log")
cancel = threading.Event()
pressed = 0.0


def press() -> None:
    """Two seconds into the first request, which takes about ten."""
    global pressed
    while not (log.exists() and "launch_slot_" in log.read_text("utf-8", "replace")):
        time.sleep(0.1)
    time.sleep(2)
    pressed = time.monotonic()
    cancel.set()


log.unlink(missing_ok=True)
threading.Thread(target=press, daemon=True).start()
try:
    LlamaMinutesWriter(LlamaSetup(Path(sys.argv[1]), Path(sys.argv[2]), log)).write(
        load("test-long").transcript, keep=None, progress=print, cancel=cancel
    )
    print("the run ended before it was cancelled")
except Cancelled:
    print(f"cancelled, and the program ended, {time.monotonic() - pressed:.1f} s after the press")
if sys.platform == "win32":
    listed = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq llama-server.exe", "/NH"])
    print("llama-server still runs" if b"llama-server" in listed else "no llama-server is left")
