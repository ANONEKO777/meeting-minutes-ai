"""The folder of every meeting. `MeetingStore` is the only writer of `meeting.json`,
`transcript.json`, `minutes.json` and `source.json`.

Every change reads, changes and writes under one lock, so an edit that arrives while a run writes
its result is never lost.
"""

from __future__ import annotations

import logging
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from backend.core import codec
from backend.core.errors import AppError
from backend.core.files import read_file, write_file
from backend.core.model import (
    Meeting,
    MeetingId,
    MeetingSource,
    MeetingState,
    Minutes,
    Transcript,
)

log = logging.getLogger(__name__)
T = TypeVar("T")

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DELETING = ".deleting-"
_RENAME_TRIES = 10
_RENAME_WAIT_S = 0.1


@dataclass(frozen=True, slots=True)
class Source:
    """The file a meeting was imported from, as it was then."""

    path: str
    size: int
    mtime_ns: int


class MeetingStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.RLock()
        root.mkdir(parents=True, exist_ok=True)

    def locked(self) -> AbstractContextManager[object]:
        """Hold off every other change, for one that touches two files."""
        return self._lock

    def recover(self) -> None:
        """Finish what a service that died left half done. A meeting whose run was cut off can be
        processed again, and that run goes on after its last finished step."""
        for left in self.root.glob(f"{_DELETING}*"):
            shutil.rmtree(left, ignore_errors=True)
        for left in (*self.root.glob("*/.*.tmp"), *self.root.glob("*/cache/.*.tmp")):
            left.unlink(missing_ok=True)
        for meeting in self.meetings():
            if meeting.state is MeetingState.PROCESSING:
                self.update(meeting.id, lambda m: replace(m, state=MeetingState.READY))

    def create(
        self,
        title: str,
        source: MeetingSource,
        *,
        duration_ms: int = 0,
        speaker_count: int | None = None,
        imported_from: Source | None = None,
    ) -> Meeting:
        now = datetime.now().astimezone()
        recorded = source is MeetingSource.RECORDED
        meeting = Meeting(
            id=MeetingId(f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"),
            title=title,
            created_at=now.isoformat(timespec="milliseconds"),
            duration_ms=duration_ms,
            source=source,
            state=MeetingState.RECORDING if recorded else MeetingState.READY,
            speaker_count=speaker_count,
            series_id=None,
            last_run=None,
        )
        folder = self.root / meeting.id
        folder.mkdir()
        if imported_from is not None:
            write_file(folder / "source.json", codec.document(imported_from))
        write_file(folder / "meeting.json", codec.document(meeting))
        return meeting

    def folder(self, meeting_id: str) -> Path:
        folder = self.root / meeting_id
        if not _ID.fullmatch(meeting_id) or not (folder / "meeting.json").is_file():
            raise AppError("meeting_not_found", "找不到這場會議。", status=404)
        return folder

    def meetings(self) -> list[Meeting]:
        found: list[Meeting] = []
        for file in self.root.glob("*/meeting.json"):
            if file.parent.name.startswith(_DELETING):
                continue
            try:
                found.append(codec.parse(Meeting, read_file(file)))
            except (OSError, ValueError) as exc:
                log.warning("skipping the meeting in %s: %s", file.parent.name, type(exc).__name__)
        return sorted(found, key=lambda m: datetime.fromisoformat(m.created_at), reverse=True)

    def meeting(self, meeting_id: str) -> Meeting:
        return _read(Meeting, self.folder(meeting_id) / "meeting.json")

    def source(self, meeting_id: str) -> Source:
        return _read(Source, self.folder(meeting_id) / "source.json")

    def transcript(self, meeting_id: str) -> Transcript | None:
        return _read_if_there(Transcript, self.folder(meeting_id) / "transcript.json")

    def minutes(self, meeting_id: str) -> Minutes | None:
        return _read_if_there(Minutes, self.folder(meeting_id) / "minutes.json")

    def update(self, meeting_id: str, change: Callable[[Meeting], Meeting]) -> Meeting:
        with self._lock:
            meeting = change(self.meeting(meeting_id))
            write_file(self.folder(meeting_id) / "meeting.json", codec.document(meeting))
            return meeting

    def update_transcript(
        self, meeting_id: str, change: Callable[[Transcript | None], Transcript]
    ) -> Transcript:
        with self._lock:
            transcript = change(self.transcript(meeting_id))
            write_file(self.folder(meeting_id) / "transcript.json", codec.document(transcript))
            return transcript

    def update_minutes(
        self, meeting_id: str, change: Callable[[Minutes | None], Minutes]
    ) -> Minutes:
        with self._lock:
            minutes = change(self.minutes(meeting_id))
            write_file(self.folder(meeting_id) / "minutes.json", codec.document(minutes))
            return minutes

    def delete(self, meeting_id: str) -> None:
        """The rename comes first: it fails while any program has a file of the meeting open, so
        a meeting is never half deleted."""
        with self._lock:
            folder = self.folder(meeting_id)
            away = self.root / f"{_DELETING}{meeting_id}"
            for attempt in range(_RENAME_TRIES):
                try:
                    folder.rename(away)
                    break
                except PermissionError as exc:
                    if attempt == _RENAME_TRIES - 1:
                        raise AppError(
                            "meeting_in_use",
                            "這場會議的檔案正在使用中，請先停止播放或錄音再刪除。",
                            status=409,
                        ) from exc
                    time.sleep(_RENAME_WAIT_S)
        shutil.rmtree(away, ignore_errors=True)


def _read(shape: type[T], path: Path) -> T:
    try:
        return codec.parse(shape, read_file(path))
    except (FileNotFoundError, ValueError) as exc:
        if isinstance(exc, ValueError):
            log.warning("%s cannot be read: %s", path, codec.explain(exc))
        raise AppError("file_damaged", f"會議檔案「{path.name}」損壞或遺失。", status=500) from exc


def _read_if_there(shape: type[T], path: Path) -> T | None:
    return _read(shape, path) if path.is_file() else None
