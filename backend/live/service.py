from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from backend.core.errors import AppError
from backend.core.model import MeetingId
from backend.live.server import SpeechServer, crispasr_command
from backend.live.session import Ears, LiveSession
from backend.live.vad import load_vad, silero


@dataclass(frozen=True, slots=True)
class LiveFiles:
    crispasr: Path
    asr_model: Path
    vad_model: Path
    """silero_vad.onnx"""
    gpu: bool = True


def installed_ears(files: LiveFiles) -> Ears:
    if not all(path.is_file() for path in (files.crispasr, files.asr_model, files.vad_model)):
        raise AppError("live_not_installed", "即時字幕需要的模型還沒有下載，請先到設定下載。")
    network = load_vad(files.vad_model)
    command = crispasr_command(files.crispasr, files.asr_model, gpu=files.gpu)
    return Ears(SpeechServer(command, files.asr_model), lambda: silero(network))


class LiveCaptions:
    """The one live session this computer has at a time. The last one stays readable after it
    ends, until the next begins."""

    def __init__(self, meeting_folder: Callable[[MeetingId], Path], ears: Callable[[], Ears]):
        self._meeting_folder = meeting_folder
        self._ears = ears
        self._session: LiveSession | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        """Whether a speech program is loaded or loading. No other model may start then."""
        return self._session is not None and not self._session.ended

    def start(self, meeting_id: MeetingId) -> None:
        with self._lock:
            if self.active:
                raise AppError("live_busy", "已經有一場會議正在顯示即時字幕。", status=409)
            session = LiveSession(meeting_id, self._meeting_folder(meeting_id), self._ears())
            self._session = session
            session.begin()
        session.wait_until_loaded()

    def stop(self, meeting_id: MeetingId) -> None:
        """Does nothing when this meeting has no session, so asking twice is harmless."""
        session = self._session
        if session is not None and session.meeting_id == meeting_id:
            session.stop()

    def session(self, meeting_id: MeetingId) -> LiveSession:
        session = self._session
        if session is None or session.meeting_id != meeting_id:
            raise AppError("live_not_started", "這場會議還沒有開始即時字幕。", status=404)
        return session
