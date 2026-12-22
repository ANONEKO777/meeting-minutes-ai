"""Compare minutes with a meeting's key."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from backend.core.model import ActionItem, Minutes, Note, UtteranceId
from tests.minutes.eval.meetings import Expected, Meeting

_NEAR = 2
"""How many lines beside the marked ones an item may point at."""


@dataclass
class Score:
    expected: int
    found: list[str] = field(default_factory=list[str])
    missed: list[str] = field(default_factory=list[str])
    repeated: list[str] = field(default_factory=list[str])
    trapped: list[str] = field(default_factory=list[str])
    invented: list[str] = field(default_factory=list[str])
    wrong_owner: list[str] = field(default_factory=list[str])
    no_owner: list[str] = field(default_factory=list[str])
    wrong_due: list[str] = field(default_factory=list[str])
    no_due: list[str] = field(default_factory=list[str])


def _near(meeting: Meeting, key: Expected, evidence: Sequence[UtteranceId]) -> bool:
    if key.id not in meeting.tags:
        return True
    marked = {int(each[1:]) for each in meeting.tags[key.id]}
    return any(abs(int(each[1:]) - line) <= _NEAR for each in evidence for line in marked)


def compare(
    meeting: Meeting, part: str, items: Sequence[Note | ActionItem], keys: Sequence[Expected]
) -> Score:
    """Each item is the first of these that fits: an expected one, one that is neither required
    nor wrong, a trap, or an invention."""
    score = Score(len(keys))
    open_keys = list(keys)

    def fits(key: Expected, item: Note | ActionItem) -> bool:
        return key.named_in(item.text) and _near(meeting, key, item.evidence)

    def taken(trap: Expected, item: Note | ActionItem) -> bool:
        """A trap with an owner is a task given to the person who turned it down."""
        if trap.owner is None:
            return fits(trap, item)
        named = isinstance(item, ActionItem) and _owner_name(meeting, item) == trap.owner
        return named and fits(trap, item)

    for item in items:
        shown = item.text
        if isinstance(item, ActionItem):
            owner = _owner_name(meeting, item)
            shown = f"{owner or '？'}｜{item.text}｜{item.due or '-'}"
        shown += f" {[int(each[1:]) for each in item.evidence]}"
        if key := next((key for key in open_keys if fits(key, item)), None):
            open_keys.remove(key)
            score.found.append(key.id)
            if isinstance(item, ActionItem):
                _check_details(score, key, _owner_name(meeting, item), item.due, shown)
        elif any(fits(key, item) for key in keys):
            score.repeated.append(shown)
        elif any(fits(key, item) and key.only in (None, part) for key in meeting.optional):
            pass
        elif trap := next((trap for trap in meeting.traps if taken(trap, item)), None):
            score.trapped.append(f"{trap.id} {trap.kind}：{shown}")
        else:
            score.invented.append(shown)
    score.missed = [f"{key.id} {key.text}" for key in open_keys]
    return score


def _owner_name(meeting: Meeting, item: ActionItem) -> str | None:
    names = {speaker.id: speaker.name for speaker in meeting.transcript.speakers}
    return names[item.owner] if item.owner else item.owner_text


def _check_details(
    score: Score, key: Expected, owner: str | None, due: str | None, shown: str
) -> None:
    right = [each for each in (key.owner, key.owner_text, key.owner_alt) if each]
    if owner is None:
        score.no_owner.append(key.id)
    elif not any(each in owner or owner in each for each in right):
        score.wrong_owner.append(f"{key.id} 應為{'／'.join(right)}：{shown}")
    if due is None:
        if key.due:
            score.no_due.append(key.id)
    elif not any(re.search(each, due) for each in [*key.due_ok, *([key.due] if key.due else [])]):
        score.wrong_due.append(f"{key.id} 應為{key.due}：{due}")


@dataclass
class Report:
    decisions: Score
    action_items: Score
    open_questions: Score


def score(meeting: Meeting, minutes: Minutes) -> Report:
    return Report(
        compare(meeting, "decisions", minutes.decisions, meeting.decisions),
        compare(meeting, "action_items", minutes.action_items, meeting.action_items),
        compare(meeting, "open_questions", minutes.open_questions, meeting.open_questions),
    )
