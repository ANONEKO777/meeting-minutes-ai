from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from backend.core.errors import AppError
from backend.core.model import Span, SpeakerTurn


class NoDiarizer:
    """Stands in until a diarizer is installed. What was recognised is kept, so the next run goes
    on from here."""

    def diarize(
        self,
        wav: Path,
        spans: Sequence[Span],
        *,
        speaker_count: int | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[SpeakerTurn]:
        raise AppError(
            "diarizer_missing",
            "尚未安裝分辨說話者的模型，請先到設定下載。如果只有一個人說話，把人數設為 1 就能繼續。",
            status=409,
        )
