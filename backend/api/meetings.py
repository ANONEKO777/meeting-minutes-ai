# pyright: reportUnusedFunction=false
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.api.services import Services
from backend.core import audio, codec, edits, exports, pipeline
from backend.core.errors import AppError
from backend.core.model import (
    SCHEMA_VERSION,
    MeetingSource,
    MeetingState,
    Minutes,
    Step,
    Transcript,
)
from backend.core.store import Source

T = TypeVar("T")

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
NewId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
People = Annotated[int, Field(ge=1, le=50, strict=True)]


class Body(BaseModel):
    """A field left out stays as it is. `model_fields_set` tells that from null, which clears."""

    model_config = ConfigDict(extra="forbid")


class ImportBody(Body):
    path: str
    title: Line | None = None
    speaker_count: People | None = None


class RecordBody(Body):
    title: Line | None = None


class MeetingBody(Body):
    title: Line = ""
    speaker_count: People | None = None
    series_id: Line | None = None


class ProcessBody(Body):
    from_step: Step | None = None


class SpeakerBody(Body):
    name: Line | None


class MergeBody(Body):
    away: str = Field(alias="from")
    into: str


class UtteranceBody(Body):
    text: Words = ""
    speaker_id: str | None = None


class SplitBody(Body):
    at: Annotated[int, Field(ge=0, strict=True)]
    """How many characters of the text go to the first half."""
    new_id: NewId


class JoinBody(Body):
    next_id: str
    """The line that goes away. Named, so that the same request twice never takes a third line."""


async def _raw(request: Request) -> bytes:
    return await request.body()


def router(services: Services) -> APIRouter:
    routes = APIRouter(prefix="/api/meetings")
    store, jobs = services.store, services.jobs

    def idle(meeting_id: str) -> None:
        """For a change that a running job would write over."""
        if jobs.active(meeting_id) is not None:
            raise AppError("meeting_busy", "這場會議正在處理中，請等它完成。", status=409)

    def edit_transcript(
        meeting_id: str, change: Callable[[Transcript], Transcript]
    ) -> dict[str, Any]:
        def changed(old: Transcript | None) -> Transcript:
            if old is None:
                raise _no_transcript()
            return change(old)

        return codec.to_json(store.update_transcript(meeting_id, changed))

    @routes.get("")
    def every() -> dict[str, Any]:
        return {"meetings": [codec.to_json(meeting) for meeting in store.meetings()]}

    @routes.post("/import")
    def take_file(body: ImportBody) -> Any:
        file = Path(body.path)
        if not file.is_absolute() or not file.is_file():
            raise AppError("file_not_found", f"找不到檔案「{file.name}」。", status=404)
        found = file.stat()
        meeting = store.create(
            body.title or file.stem,
            MeetingSource.IMPORTED,
            duration_ms=audio.probe_duration_ms(file),
            speaker_count=body.speaker_count,
            imported_from=Source(str(file), found.st_size, found.st_mtime_ns),
        )
        return codec.to_json(meeting)

    @routes.post("/record")
    def record(body: RecordBody) -> dict[str, Any]:
        title = body.title or f"會議 {datetime.now():%Y-%m-%d %H:%M}"
        meeting = store.create(title, MeetingSource.RECORDED)
        return {"meeting": codec.to_json(meeting), "folder": str(store.folder(meeting.id))}

    @routes.post("/{meeting_id}/recorded")
    def recorded(meeting_id: str) -> Any:
        """Safe to repeat: only a meeting that is still recording changes."""
        folder = store.folder(meeting_id)
        if store.meeting(meeting_id).state is not MeetingState.RECORDING:
            return codec.to_json(store.meeting(meeting_id))
        length = audio.pcm_duration_ms([folder / "mic.pcm", folder / "system.pcm"])
        return codec.to_json(
            store.update(
                meeting_id, lambda m: replace(m, state=MeetingState.READY, duration_ms=length)
            )
        )

    @routes.get("/{meeting_id}")
    def detail(meeting_id: str) -> dict[str, Any]:
        job = jobs.active(meeting_id)
        transcript, minutes = store.transcript(meeting_id), store.minutes(meeting_id)
        return {
            "schema_version": SCHEMA_VERSION,
            "meeting": codec.to_json(store.meeting(meeting_id)),
            "transcript": None if transcript is None else codec.to_json(transcript),
            "minutes": None if minutes is None else codec.to_json(minutes),
            "active_job": None if job is None else job.id,
        }

    @routes.patch("/{meeting_id}")
    def change(meeting_id: str, body: MeetingBody) -> Any:
        asked = body.model_dump(include=body.model_fields_set)
        return codec.to_json(store.update(meeting_id, lambda m: replace(m, **asked)))

    @routes.delete("/{meeting_id}", status_code=204)
    def remove(meeting_id: str) -> None:
        store.folder(meeting_id)
        idle(meeting_id)
        store.delete(meeting_id)

    @routes.api_route("/{meeting_id}/audio", methods=["GET", "HEAD"])
    def sound(meeting_id: str) -> FileResponse:
        wav = store.folder(meeting_id) / "audio.wav"
        if not wav.is_file():
            raise AppError("audio_not_ready", "音檔還沒準備好。", status=404)
        return FileResponse(wav, media_type="audio/wav", headers={"cache-control": "no-cache"})

    @routes.post("/{meeting_id}/process")
    def process(meeting_id: str, body: ProcessBody | None = None) -> dict[str, str]:
        store.folder(meeting_id)
        from_step = None if body is None else body.from_step
        job = pipeline.start(store, jobs, services.ports(), meeting_id, from_step)
        return {"job_id": job.id}

    @routes.patch("/{meeting_id}/speakers/{speaker_id}")
    def rename(meeting_id: str, speaker_id: str, body: SpeakerBody) -> Any:
        return edit_transcript(
            meeting_id, lambda old: edits.rename_speaker(old, speaker_id, body.name)
        )

    @routes.post("/{meeting_id}/speakers/merge")
    def merge(meeting_id: str, body: MergeBody) -> Any:
        store.folder(meeting_id)
        idle(meeting_id)
        with store.locked():
            old = store.transcript(meeting_id)
            if old is None:
                raise _no_transcript()
            merged = edits.merge_speakers(old, body.away, body.into)
            # The minutes first: if this stops here, asking again finishes it.
            if (minutes := store.minutes(meeting_id)) is not None:
                moved = edits.merge_owners(minutes, body.away, body.into)
                store.update_minutes(meeting_id, lambda _: moved)
            return codec.to_json(store.update_transcript(meeting_id, lambda _: merged))

    @routes.patch("/{meeting_id}/utterances/{utterance_id}")
    def reword(meeting_id: str, utterance_id: str, body: UtteranceBody) -> Any:
        given = body.model_fields_set
        return edit_transcript(
            meeting_id,
            lambda old: edits.edit_utterance(
                old,
                utterance_id,
                text=body.text if "text" in given else None,
                speaker=(body.speaker_id,) if "speaker_id" in given else None,
            ),
        )

    @routes.post("/{meeting_id}/utterances/{utterance_id}/split")
    def split(meeting_id: str, utterance_id: str, body: SplitBody) -> Any:
        store.folder(meeting_id)
        idle(meeting_id)
        with store.locked():
            cut = edit_transcript(
                meeting_id,
                lambda old: edits.split_utterance(old, utterance_id, body.at, body.new_id),
            )
            # The transcript first: evidence never names a line that is not there yet.
            if (minutes := store.minutes(meeting_id)) is not None:
                cited = edits.cite_both_halves(minutes, utterance_id, body.new_id)
                store.update_minutes(meeting_id, lambda _: cited)
            return cut

    @routes.post("/{meeting_id}/utterances/{utterance_id}/join")
    def join(meeting_id: str, utterance_id: str, body: JoinBody) -> Any:
        store.folder(meeting_id)
        idle(meeting_id)
        with store.locked():
            old = store.transcript(meeting_id)
            if old is None:
                raise _no_transcript()
            whole = edits.join_utterances(old, utterance_id, body.next_id)
            # The minutes first: evidence never names a line that is gone.
            if (minutes := store.minutes(meeting_id)) is not None:
                cited = edits.cite_kept_line(minutes, body.next_id, utterance_id)
                store.update_minutes(meeting_id, lambda _: cited)
            return codec.to_json(store.update_transcript(meeting_id, lambda _: whole))

    @routes.put("/{meeting_id}/wording")
    def write_wording(meeting_id: str, data: Annotated[bytes, Depends(_raw)]) -> Any:
        store.folder(meeting_id)
        idle(meeting_id)
        new = _parsed(edits.Wording, data)
        with store.locked():
            said = edit_transcript(meeting_id, lambda old: edits.reword(old, new.lines))
            minutes, transcript = new.minutes, store.transcript(meeting_id)
            if minutes is not None and transcript is not None:
                kept = edits.grounded(minutes, transcript)
                store.update_minutes(meeting_id, lambda _: kept)
            return said

    @routes.put("/{meeting_id}/minutes")
    def write_minutes(meeting_id: str, data: Annotated[bytes, Depends(_raw)]) -> Any:
        store.folder(meeting_id)
        idle(meeting_id)
        new = _parsed(Minutes, data)
        transcript = store.transcript(meeting_id)
        if transcript is None:
            raise _no_transcript()
        saved = store.update_minutes(
            meeting_id, lambda old: edits.grounded(edits.saved_by_person(new, old), transcript)
        )
        return codec.to_json(saved)

    @routes.get("/{meeting_id}/export")
    def export(meeting_id: str, format: str) -> Response:
        chosen = exports.FORMATS.get(format)
        if chosen is None:
            raise AppError("unknown_format", "不支援這種匯出格式。", status=422)
        meeting, transcript = store.meeting(meeting_id), store.transcript(meeting_id)
        if transcript is None:
            raise _no_transcript()
        content = exports.Content(meeting, transcript, store.minutes(meeting_id))
        name = quote(exports.file_name(meeting, format), safe="")
        return Response(
            chosen.render(content),
            media_type=chosen.media_type,
            headers={"content-disposition": f"attachment; filename*=UTF-8''{name}"},
        )

    return routes


def _parsed(shape: type[T], data: bytes) -> T:
    try:
        return codec.parse(shape, data)
    except ValueError as exc:
        raise AppError(
            "invalid_request", f"會議內容的格式不正確（{codec.explain(exc)}）。", status=422
        ) from exc


def _no_transcript() -> AppError:
    return AppError("no_transcript", "這場會議還沒有逐字稿。", status=409)
