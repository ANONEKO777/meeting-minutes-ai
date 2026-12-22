"""Silero VAD, one frame at a time. Copied from the subtitle project's `core/vad.py`."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from backend.core.errors import AppError
from backend.live.audio import SAMPLE_RATE
from backend.live.segmenter import SpeechScore

_CONTEXT_SAMPLES = 64


def load_vad(model: Path) -> Any:
    """The loaded network. It keeps nothing between calls, so both tracks share it."""
    # Set before onnxruntime starts: it stops the uploader some builds have. The call below stops
    # the Windows event tracing, which ignores the variable.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    ort: Any = importlib.import_module("onnxruntime")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    try:
        return ort.InferenceSession(
            str(model), sess_options=options, providers=["CPUExecutionProvider"]
        )
    except Exception as error:  # onnxruntime's own error types all derive from Exception
        raise AppError(
            "vad_damaged", "語音偵測模型無法載入，請到設定重新下載。", status=500
        ) from error


def silero(network: Any) -> SpeechScore:
    """A score for one track, with the state of that track."""
    state = np.zeros((2, 1, 128), dtype=np.float32)
    context = np.zeros(_CONTEXT_SAMPLES, dtype=np.float32)
    rate = np.array(SAMPLE_RATE, dtype=np.int64)

    def score(frame: NDArray[np.float32]) -> float:
        nonlocal state, context
        window = np.concatenate([context, frame])[None, :]
        out, state = network.run(None, {"input": window, "state": state, "sr": rate})
        context = frame[-_CONTEXT_SAMPLES:]
        return float(out[0, 0])

    return score
