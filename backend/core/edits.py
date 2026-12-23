"""What a person changes in a transcript or its minutes. Pure: each takes the old value and gives
the new one."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TypeVar

from backend.core.errors import AppError
from backend.core.merge import joined
from backend.core.model import (
    ActionItem,
    Minutes,
    Note,
    Origin,
    Removed,
    SpeakerId,
    Term,
    Transcript,
    Utterance,
    UtteranceId,
)

Item = TypeVar("Item", Note, ActionItem)


@dataclass(frozen=True, slots=True)
class Worded:
    """The words of one line, and whose they are."""

    id: UtteranceId
    text: str
    origin: Origin


@dataclass(frozen=True, slots=True)
class Wording:
    """A name corrected all over a meeting, or that taken back. `origin` counts as it is sent, which
    no other change allows: taking a correction back gives a line back to the model, and minutes
    with a corrected name are still the model's, so the next run may write them again."""

    lines: tuple[Worded, ...]
    minutes: Minutes | None


CUT_ROUNDING_MS = 2
"""How far a cut may be from the share of its halves once other cuts of the line are joined."""


def _no_speaker() -> AppError:
    return AppError("speaker_not_found", "找不到這位說話者。", status=404)


def _no_utterance() -> AppError:
    return AppError("utterance_not_found", "找不到這句話。", status=404)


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
    def moved(items: tuple[ActionItem, ...]) -> tuple[ActionItem, ...]:
        return tuple(
            replace(item, owner=SpeakerId(into)) if item.owner == away else item for item in items
        )

    return replace(
        minutes,
        action_items=moved(minutes.action_items),
        removed=replace(minutes.removed, action_items=moved(minutes.removed.action_items)),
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
        raise _no_utterance()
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


def reword(transcript: Transcript, lines: Sequence[Worded]) -> Transcript:
    given = {line.id: line for line in lines}
    if not given.keys() <= {u.id for u in transcript.utterances}:
        raise _no_utterance()
    if not all(line.text.strip() for line in lines):
        raise AppError("empty_line", "更正之後不能有空白的句子。", status=422)
    return replace(
        transcript,
        utterances=tuple(
            replace(u, text=line.text, origin=line.origin) if (line := given.get(u.id)) else u
            for u in transcript.utterances
        ),
    )


def _cut_ms(start_ms: int, end_ms: int, before: str, after: str) -> int:
    """When `before` ends and `after` begins, by their lengths."""
    return start_ms + (end_ms - start_ms) * len(before) // len(before + after)


def split_utterance(transcript: Transcript, utterance_id: str, at: int, new_id: str) -> Transcript:
    """The line cut after `at` characters. The first half keeps the id, the second takes `new_id`.
    Both are the person's. Asking again with the same `new_id` changes nothing."""
    line = next((u for u in transcript.utterances if u.id == utterance_id), None)
    if line is None:
        raise _no_utterance()
    if any(u.id == new_id for u in transcript.utterances):
        return transcript
    # The space at the cut stays with the first half, so that joining the halves gives it back.
    at += len(line.text[at:]) - len(line.text[at:].lstrip())
    halves = line.text[:at], line.text[at:]
    if not all(any(char.isalnum() for char in half) for half in halves):
        raise AppError(
            "nothing_to_split",
            "切開的位置前後都要有字。請把游標移到另一個人開始說話的地方。",
            status=422,
        )
    cut_ms = _cut_ms(line.start_ms, line.end_ms, *halves)
    first = replace(line, end_ms=cut_ms, text=halves[0], origin=Origin.USER)
    second = replace(first, id=UtteranceId(new_id), start_ms=cut_ms, end_ms=line.end_ms)
    second = replace(second, text=halves[1])
    rest = (u for u in transcript.utterances if u is not line)
    # By time again, because a line of the other track may begin before the second half does.
    ordered = sorted((*rest, first, second), key=lambda u: (u.start_ms, u.end_ms))
    return replace(transcript, utterances=tuple(ordered))


def join_utterances(transcript: Transcript, utterance_id: str, next_id: str) -> Transcript:
    """The line together with `next_id`, the next line of its track. The line keeps its id and its
    speaker, and becomes the person's. Without `next_id` nothing changes: it was joined before."""
    lines = transcript.utterances
    first = next((u for u in lines if u.id == utterance_id), None)
    if first is None:
        raise _no_utterance()
    if all(u.id != next_id for u in lines):
        return transcript
    # The track, not the list: a word of the other side may stand between the halves of a cut. And
    # a rerun lets a person's line own its stretch of one track, so it cannot hold words of two.
    after = (u for u in lines[lines.index(first) + 1 :] if u.track is first.track)
    second = next(after, None)
    if second is None or second.id != next_id:
        raise AppError(
            "not_next_line",
            "這兩句不是前後相連的句子，不能合併。請重新打開這場會議再試一次。",
            status=409,
        )
    whole = replace(
        first,
        end_ms=max(first.end_ms, second.end_ms),
        text=_whole_text(first, second),
        origin=Origin.USER,
    )
    left = (whole if u is first else u for u in lines if u is not second)
    ordered = sorted(left, key=lambda u: (u.start_ms, u.end_ms))
    return replace(transcript, utterances=tuple(ordered))


def _whole_text(first: Utterance, second: Utterance) -> str:
    """Two halves of a cut give back what was cut, even inside a word."""
    cut_ms = _cut_ms(first.start_ms, second.end_ms, first.text, second.text)
    halves = (
        first.origin is second.origin is Origin.USER
        and first.end_ms == second.start_ms
        and abs(first.end_ms - cut_ms) <= CUT_ROUNDING_MS
    )
    if halves or first.text[-1:].isspace():
        return first.text + second.text
    return joined(first.text, second.text)


def _with_evidence(
    minutes: Minutes, change: Callable[[tuple[UtteranceId, ...]], tuple[UtteranceId, ...]]
) -> Minutes:
    def cited(items: tuple[Item, ...]) -> tuple[Item, ...]:
        return tuple(replace(item, evidence=change(item.evidence)) for item in items)

    removed = minutes.removed
    return replace(
        minutes,
        removed=Removed(
            cited(removed.points),
            cited(removed.decisions),
            cited(removed.action_items),
            cited(removed.open_questions),
            cited(removed.proposals),
        ),
        chapters=tuple(replace(c, points=cited(c.points)) for c in minutes.chapters),
        decisions=cited(minutes.decisions),
        action_items=cited(minutes.action_items),
        open_questions=cited(minutes.open_questions),
        proposals=cited(minutes.proposals),
    )


def cite_both_halves(minutes: Minutes, first: str, second: str) -> Minutes:
    """What pointed at the line that was cut points at both halves, because nobody can tell which
    of them it was about."""

    def halves(evidence: tuple[UtteranceId, ...]) -> tuple[UtteranceId, ...]:
        if first not in evidence or second in evidence:
            return evidence
        after = evidence.index(UtteranceId(first)) + 1
        return (*evidence[:after], UtteranceId(second), *evidence[after:])

    return _with_evidence(minutes, halves)


def cite_kept_line(minutes: Minutes, gone: str, kept: str) -> Minutes:
    """What pointed at the line that is gone points at the kept one, once."""

    def line(id: UtteranceId) -> UtteranceId:
        return UtteranceId(kept) if id == gone else id

    moved = _with_evidence(minutes, lambda evidence: tuple(dict.fromkeys(map(line, evidence))))
    return replace(moved, terms=tuple(replace(t, first=line(t.first)) for t in moved.terms))


def _marked(new: tuple[Item, ...], old: Iterable[Item]) -> tuple[Item, ...]:
    before = {item.id: item for item in old}
    return tuple(
        item if before.get(item.id) == item else replace(item, origin=Origin.USER) for item in new
    )


_NOTHING = Minutes("", Origin.MODEL, (), (), (), (), ())


def saved_by_person(new: Minutes, old: Minutes | None) -> Minutes:
    """`new` with everything that differs from `old` marked as the person's, whatever the client
    said, because `origin` is what protects it from the next run. Each list is compared with itself,
    so an item moved to another list is the person's. A deleted item that is put back as it was is
    no change of the person."""
    same_summary = old is not None and new.summary == old.summary
    was = old or _NOTHING
    gone = was.removed
    points = [*(p for c in was.chapters for p in c.points), *gone.points]
    return replace(
        new,
        summary_origin=new.summary_origin if same_summary else Origin.USER,
        chapters=tuple(replace(c, points=_marked(c.points, points)) for c in new.chapters),
        decisions=_marked(new.decisions, (*was.decisions, *gone.decisions)),
        action_items=_marked(new.action_items, (*was.action_items, *gone.action_items)),
        open_questions=_marked(new.open_questions, (*was.open_questions, *gone.open_questions)),
        proposals=_marked(new.proposals, (*was.proposals, *gone.proposals)),
    )


def grounded(minutes: Minutes, transcript: Transcript) -> Minutes:
    """`minutes` pointing only at what the transcript has. An item of the model with nothing left
    to point at is dropped, one of a person stays, and so does the record of what was deleted."""
    said = {u.id for u in transcript.utterances}
    people = {s.id for s in transcript.speakers}

    def evidenced(items: tuple[Item, ...]) -> tuple[Item, ...]:
        return tuple(i for i in items if i.evidence or i.origin is Origin.USER)

    def term(item: Term) -> bool:
        return item.first in said

    minutes = _with_evidence(minutes, lambda lines: tuple(e for e in lines if e in said))
    return replace(
        minutes,
        chapters=tuple(replace(c, points=evidenced(c.points)) for c in minutes.chapters),
        decisions=evidenced(minutes.decisions),
        action_items=tuple(
            replace(item, owner=item.owner if item.owner in people else None)
            for item in evidenced(minutes.action_items)
        ),
        open_questions=evidenced(minutes.open_questions),
        proposals=evidenced(minutes.proposals),
        terms=tuple(filter(term, minutes.terms)),
    )
