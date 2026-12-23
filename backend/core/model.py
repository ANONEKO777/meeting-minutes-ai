"""The shapes every part of the app shares. `docs/SPEC.md` says who writes each one.

Times are integer milliseconds from the start of the meeting's audio. The JSON on disk and on the
wire has the same field names; `app/src/api/types.ts` mirrors it and `contract/` holds one sample
that both sides parse in their tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import NewType

MeetingId = NewType("MeetingId", str)
SpeakerId = NewType("SpeakerId", str)
UtteranceId = NewType("UtteranceId", str)
ItemId = NewType("ItemId", str)

SCHEMA_VERSION = 1


class Track(StrEnum):
    """Where a sound came from. An imported file has one track, a recording has two."""

    MIX = "mix"
    MIC = "mic"
    SYSTEM = "system"


class Origin(StrEnum):
    """Who last wrote a value. Regenerating never replaces a `USER` value."""

    MODEL = "model"
    USER = "user"


class MeetingSource(StrEnum):
    IMPORTED = "imported"
    RECORDED = "recorded"


class MeetingState(StrEnum):
    RECORDING = "recording"
    READY = "ready"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class Step(StrEnum):
    """The steps of a run, in order. Each keeps its result, so a stopped run goes on from there."""

    AUDIO = "audio"
    VAD = "vad"
    ASR = "asr"
    DIARIZE = "diarize"
    MERGE = "merge"
    MINUTES = "minutes"


class ActionStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class LastRun:
    """How the last run that was not cancelled ended."""

    skipped: tuple[Step, ...]
    """The steps the app had nothing to do them with, such as a model that is not downloaded."""
    problem: str | None
    """Why it failed, for a person to read. None when it did not."""


@dataclass(frozen=True, slots=True)
class Meeting:
    id: MeetingId
    title: str
    created_at: str
    """ISO 8601 with offset."""
    duration_ms: int
    source: MeetingSource
    state: MeetingState
    speaker_count: int | None
    """What the person said, or None to let the diarizer estimate it."""
    series_id: str | None
    last_run: LastRun | None


@dataclass(frozen=True, slots=True)
class Span:
    start_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class AsrSegment:
    """One recognised stretch, as an engine gives it, before anybody is attached to it."""

    start_ms: int
    end_ms: int
    text: str
    track: Track


@dataclass(frozen=True, slots=True)
class SpeakerTurn:
    """One stretch where the diarizer heard one voice. Turns of different speakers may overlap."""

    start_ms: int
    end_ms: int
    speaker_id: SpeakerId


@dataclass(frozen=True, slots=True)
class Speaker:
    id: SpeakerId
    label: str
    """The name nobody chose, such as 說話者 1."""
    name: str | None
    """The name the person gave."""


@dataclass(frozen=True, slots=True)
class Utterance:
    id: UtteranceId
    """Kept through edits, because decisions and action items point at it."""
    start_ms: int
    end_ms: int
    speaker_id: SpeakerId | None
    text: str
    track: Track
    origin: Origin


@dataclass(frozen=True, slots=True)
class Transcript:
    speakers: tuple[Speaker, ...]
    utterances: tuple[Utterance, ...]


@dataclass(frozen=True, slots=True)
class Note:
    """A discussion point, a decision, an open question or a proposal. `evidence` is never empty
    when the model wrote it: an item the model cannot point at the transcript for is dropped."""

    id: ItemId
    text: str
    evidence: tuple[UtteranceId, ...]
    origin: Origin


@dataclass(frozen=True, slots=True)
class ActionItem:
    id: ItemId
    text: str
    owner: SpeakerId | None
    owner_text: str | None
    """The owner as it was said, when it is nobody who spoke."""
    due: str | None
    """As it was said, such as 下週三. Never a date the model worked out."""
    status: ActionStatus
    evidence: tuple[UtteranceId, ...]
    origin: Origin


@dataclass(frozen=True, slots=True)
class Chapter:
    id: ItemId
    title: str
    start_ms: int
    end_ms: int
    points: tuple[Note, ...]


@dataclass(frozen=True, slots=True)
class Term:
    text: str
    kind: str
    count: int
    first: UtteranceId


@dataclass(frozen=True, slots=True)
class Removed:
    """What a person deleted, as it stood, so that the next run leaves it out."""

    points: tuple[Note, ...] = ()
    decisions: tuple[Note, ...] = ()
    action_items: tuple[ActionItem, ...] = ()
    open_questions: tuple[Note, ...] = ()
    proposals: tuple[Note, ...] = ()


@dataclass(frozen=True, slots=True)
class Minutes:
    """The fields with a default came later, and a file from before has none of them."""

    summary: str
    summary_origin: Origin
    chapters: tuple[Chapter, ...]
    decisions: tuple[Note, ...]
    action_items: tuple[ActionItem, ...]
    open_questions: tuple[Note, ...]
    terms: tuple[Term, ...]
    removed: Removed = Removed()
    gaps: tuple[Span, ...] = ()
    """The stretches the model could not read, at least in part, so something may be missing."""
    proposals: tuple[Note, ...] = ()
    """What somebody suggested and the model did not see settled. Many of these were agreed on after
    all, so a person can turn one into a decision or an action item."""


@dataclass(frozen=True, slots=True)
class LiveCaption:
    """A caption while the meeting is on. The same `id` is sent again until `final` is true."""

    id: str
    track: Track
    start_ms: int
    end_ms: int
    text: str
    final: bool
