from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from backend.core.errors import AppError
from backend.core.model import MeetingId
from backend.core.vad import load, speech_score
from backend.live.server import Family, SpeechServer, crispasr_command
from backend.live.session import Ears, LiveSession


@dataclass(frozen=True, slots=True)
class LiveFiles:
    crispasr: Path
    asr_model: Path
    vad_model: Path
    """silero_vad.onnx"""
    family: Family = "qwen3"
    gpu: bool = True
    terms: tuple[str, ...] = ()
    """What the program is told to listen for."""
    names: tuple[str, ...] = ()
    """How the captions spell them."""


def installed_ears(files: LiveFiles) -> Ears:
    if not all(path.is_file() for path in (files.crispasr, files.asr_model, files.vad_model)):
        raise AppError("live_not_installed", "即時字幕需要的模型還沒有下載，請先到設定下載。")
    network = load(files.vad_model)
    command = crispasr_command(
        files.crispasr, files.asr_model, family=files.family, gpu=files.gpu, terms=files.terms
    )
    server = SpeechServer(command, files.asr_model)
    return Ears(server, lambda: speech_score(network), files.names, files.terms)


class LiveCaptions:
    """The one live session this computer has at a time. The last one stays readable after it
    ends, until the next begins."""

    def __init__(
        self,
        meeting_folder: Callable[[MeetingId], Path],
        ears: Callable[[], Ears],
        model_gate: threading.Lock,
    ) -> None:
        """`model_gate` is held by whoever has a model loaded, here from the start of a session
        until its speech program is gone."""
        self._meeting_folder = meeting_folder
        self._ears = ears
        self._gate = model_gate
        self._session: LiveSession | None = None
        self._lock = threading.Lock()

    def start(self, meeting_id: MeetingId) -> None:
        """Returns when the model is loaded. Until then the recording already goes on, and what
        it holds by then is captioned. A meeting whose session is on keeps that session: the
        window asks again when it reloads during a recording."""
        with self._lock:
            session = self._session
            if session is None or session.ended:
                session = self._begin(meeting_id)
            elif session.meeting_id != meeting_id:
                raise AppError("live_busy", "已經有一場會議正在顯示即時字幕。", status=409)
        session.wait_until_loaded()

    def _begin(self, meeting_id: MeetingId) -> LiveSession:
        if not self._gate.acquire(blocking=False):
            raise AppError("model_busy", "電腦正在處理會議，完成後才能開始即時字幕。", status=409)
        try:
            folder = self._meeting_folder(meeting_id)
            session = LiveSession(meeting_id, folder, self._ears(), self._gate.release)
            session.begin()
        except BaseException:
            self._gate.release()
            raise
        self._session = session
        return session

    def stop(self, meeting_id: MeetingId) -> None:
        """Does nothing when this meeting has no session, so asking twice is harmless."""
        session = self._session
        if session is not None and session.meeting_id == meeting_id:
            session.stop()

    def shutdown(self) -> None:
        """For when the backend ends: leaves what is not captioned yet."""
        if self._session is not None:
            self._session.stop(drain_s=0)

    def session(self, meeting_id: MeetingId) -> LiveSession:
        session = self._session
        if session is None or session.meeting_id != meeting_id:
            raise AppError("live_not_started", "這場會議還沒有開始即時字幕。", status=404)
        return session
