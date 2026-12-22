"""A backend with nothing but live captions, for `measure_live.py`.

python -m tests.live.live_app <port> <meetings folder> <crispasr> <asr model> <vad model>"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from backend.api.live import router
from backend.live.service import LiveCaptions, LiveFiles, installed_ears

if __name__ == "__main__":
    folder, crispasr, asr_model, vad_model = map(Path, sys.argv[2:])
    files = LiveFiles(crispasr, asr_model, vad_model)
    app = FastAPI()
    live = LiveCaptions(lambda m: folder / m, lambda: installed_ears(files), threading.Lock())
    app.include_router(router(live))
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
