"""The one place that starts onnxruntime, which ships no type information."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any

from backend.core.errors import AppError


def open_session(model: Path, *, threads: int, damaged: str) -> Any:
    """`damaged` is what a person reads when the file does not load."""
    # The variable stops the uploader of the builds that have one, the call the Windows event
    # tracing. Both are needed.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    ort: Any = importlib.import_module("onnxruntime")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    # The arena keeps the most memory it ever used.
    options.enable_cpu_mem_arena = False
    try:
        return ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    except Exception as exc:  # onnxruntime has no common error type of its own
        raise AppError("model_damaged", damaged, status=409) from exc
