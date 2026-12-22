"""What a person changes in a transcript or its minutes. Pure: each takes the old value and gives
the new one."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TypeVar

from backend.core.errors import AppError
from backend.core.model import (
    ActionItem,
    ItemId,
    Minutes,
    Note,
    Origin,
    SpeakerId,
    Term,
    Transcript,
    Utterance,
)

Item = TypeVar("Item", Note, ActionItem)


def _no_speaker() -> AppError:
    return AppError("speaker_not_found", "找不到這位說話者。", status=404)


def rename_speaker(transcript: Transcript, speaker_id: str, name: str | None) -> Transcript:
    if all(s.id != speaker_id for s in transcript.speakers):
        raise _no_speaker()
    return replace(
        transcript,
        speakers=tuple(
            replace(s, name=name) if s.id == speaker_id else s for s in transcript.speakers
        ),
    )


def merge_speakers(transcript: Transcript, away: str, into: str) -> Transcript:
    """`away` was `into` all along. `into` keeps its name, or takes the other's when it has none."""
    known = {s.id: s for s in transcript.speakers}
    gone, stays = known.get(SpeakerId(away)), known.get(SpeakerId(into))
    if gone is None or stays is None:
        raise _no_speaker()
    if gone is stays:
        raise AppError("same_speaker", "不能把說話者和自己合併。")
    return Transcript(
        tuple(
            replace(s, name=s.name or gone.name) if s is stays else s
            for s in transcript.speakers
            if s is not gone
        ),
        tuple(
            replace(u, speaker_id=stays.id) if u.speaker_id == gone.id else u
            for u in transcript.utterances
        ),
    )


def merge_owners(minutes: Minutes, away: str, into: str) -> Minutes:
    return replace(
        minutes,
        action_items=tuple(
            replace(item, owner=SpeakerId(into)) if item.owner == away else item
            for item in minutes.action_items
        ),
    )


def edit_utterance(
    transcript: Transcript,
    utterance_id: str,
    *,
    text: str | None = None,
    speaker: tuple[str | None] | None = None,
) -> Transcript:
    """`speaker` is a tuple of one, because None inside it means nobody and None means no change."""
    if all(u.id != utterance_id for u in transcript.utterances):
        raise AppError("utterance_not_found", "找不到這句話。", status=404)
    if speaker is not None and speaker[0] is not None:
        if all(s.id != speaker[0] for s in transcript.speakers):
            raise _no_speaker()

    def changed(said: Utterance) -> Utterance:
        new = said if text is None else replace(said, text=text)
        if speaker is not None:
            new = replace(new, speaker_id=None if speaker[0] is None else SpeakerId(speaker[0]))
        return said if new == said else replace(new, origin=Origin.USER)

    return replace(
        transcript,
        utterances=tuple(changed(u) if u.id == utterance_id else u for u in transcript.utterances),
    )


def _marked(new: tuple[Item, ...], old: Mapping[ItemId, Note | ActionItem]) -> tuple[Item, ...]:
    return tuple(
        item if old.get(item.id) == item else replace(item, origin=Origin.USER) for item in new
    )


def saved_by_person(new: Minutes, old: Minutes | None) -> Minutes:
    """`new` with everything that differs from `old` marked as the person's, whatever the client
    said, because `origin` is what protects it from the next run."""
    before: dict[ItemId, Note | ActionItem] = {}
    if old is not None:
        notes = [*old.decisions, *old.open_questions, *(p for c in old.chapters for p in c.points)]
        before = {item.id: item for item in (*notes, *old.action_items)}
    same_summary = old is not None and new.summary == old.summary
    return replace(
        new,
        summary_origin=new.summary_origin if same_summary else Origin.USER,
        chapters=tuple(replace(c, points=_marked(c.points, before)) for c in new.chapters),
        decisions=_marked(new.decisions, before),
        action_items=_marked(new.action_items, before),
        open_questions=_marked(new.open_questions, before),
    )


def grounded(minutes: Minutes, transcript: Transcript) -> Minutes:
    """`minutes` pointing only at what the transcript has. An item of the model with nothing left
    to point at is dropped, one of a person stays."""
    said = {u.id for u in transcript.utterances}
    people = {s.id for s in transcript.speakers}

    def evidenced(items: tuple[Item, ...]) -> tuple[Item, ...]:
        cut = [replace(i, evidence=tuple(e for e in i.evidence if e in said)) for i in items]
        return tuple(i for i in cut if i.evidence or i.origin is Origin.USER)

    def term(item: Term) -> bool:
        return item.first in said

    return replace(
        minutes,
        chapters=tuple(replace(c, points=evidenced(c.points)) for c in minutes.chapters),
        decisions=evidenced(minutes.decisions),
        action_items=tuple(
            replace(item, owner=item.owner if item.owner in people else None)
            for item in evidenced(minutes.action_items)
        ),
        open_questions=evidenced(minutes.open_questions),
        terms=tuple(filter(term, minutes.terms)),
    )
