"""A backend with nothing but live captions, for `measure_live.py`.

python -m tests.live.live_app <port> <meetings folder> <crispasr> <asr model> <vad model>"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from backend.api.live import router
from backend.live.server import SpeechServer, crispasr_command
from backend.live.service import LiveCaptions, LiveFiles, installed_ears
from backend.live.session import Ears
from tests.live.bench_engines import whisper_in_crispasr

if __name__ == "__main__":
    folder, crispasr, asr_model, vad_model = map(Path, sys.argv[2:])
    files = LiveFiles(crispasr, asr_model, vad_model)
    app = FastAPI()

    def ears() -> Ears:
        found = installed_ears(files)
        if "whisper" not in asr_model.parent.name:
            return found
        command = whisper_in_crispasr(crispasr_command(crispasr, asr_model))
        return Ears(SpeechServer(command, asr_model), found.new_score)

    live = LiveCaptions(lambda m: folder / m, ears, threading.Lock())
    app.include_router(router(live))
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
