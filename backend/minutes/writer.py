"""The `MinutesWriter` that runs a local model with llama-server."""

from __future__ import annotations

import itertools
import logging
import re
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TypeVar

from backend.core.errors import AppError
from backend.core.model import (
    ActionItem,
    ActionStatus,
    Chapter,
    ItemId,
    Minutes,
    Note,
    Origin,
    Removed,
    Span,
    Term,
    Transcript,
)
from backend.core.ports import Cancelled
from backend.llm.client import Chat, LlmError, ReplyError
from backend.llm.server import LlamaServer, LlamaSetup
from backend.minutes.blocks import Block, cut
from backend.minutes.compose import group, summarize
from backend.minutes.extract import (
    Decided,
    Found,
    FoundTask,
    Notes,
    Topic,
    read_decisions,
    read_notes,
    read_tasks,
)
from backend.minutes.figures import at_odds
from backend.minutes.firm import SecondLook
from backend.minutes.merge import (
    Decision,
    Judge,
    Relation,
    are_twins,
    candidates,
    settle,
)
from backend.minutes.timeline import Timeline
from backend.minutes.wording import likeness

log = logging.getLogger(__name__)
Item = TypeVar("Item", Note, ActionItem)

_STEPS_AFTER_BLOCKS = 3
_REPLACING = "（取代先前的「"
_OPENING = re.compile("^(?:建議|決定|決議|考慮|提議|確定|確認)")
_BEFORE = re.compile("(?:之前|以前|前)$")
"""「下週五」 and 「下週五之前」 are one deadline."""


@dataclass(frozen=True, slots=True)
class Limits:
    """`block_tokens` is what one request reads, with `overlap_tokens` of it repeated from the
    request before. A smaller block makes the model miss less and takes more requests."""

    block_tokens: int = 2000
    overlap_tokens: int = 250


class LlamaMinutesWriter:
    def __init__(self, setup: LlamaSetup, limits: Limits | None = None) -> None:
        self._setup, self._limits = setup, limits or Limits()

    def write(
        self,
        transcript: Transcript,
        *,
        keep: Minutes | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> Minutes:
        if not any(line.text.strip() for line in transcript.utterances):
            raise AppError("minutes_no_speech", "逐字稿沒有內容，無法整理會議紀錄。")
        with LlamaServer(self._setup, cancel) as server:
            return write_minutes(
                transcript,
                server.client(),
                keep=keep,
                progress=progress,
                cancel=cancel,
                limits=self._limits,
            )


def write_minutes(
    transcript: Transcript,
    chat: Chat,
    *,
    keep: Minutes | None,
    progress: Callable[[float], None],
    cancel: threading.Event,
    limits: Limits,
) -> Minutes:
    blocks = cut(transcript, limits.block_tokens, limits.overlap_tokens)
    steps = len(blocks) + _STEPS_AFTER_BLOCKS
    done = itertools.count(1)

    def step() -> None:
        progress(next(done) / steps)
        if cancel.is_set():
            raise Cancelled

    try:
        reading = _read_all(chat, blocks, Timeline(transcript), step)
        return _Assembly(transcript, chat, keep, step).minutes(reading)
    except LlmError as exc:
        log.error("the language model stopped answering: %s", exc)
        raise AppError("llm_stopped", "整理會議紀錄的模型中途停止了，請再試一次。") from exc


@dataclass(slots=True)
class _Reading:
    """What all blocks gave. `proposed` was brought up and not settled, and `failed` holds the
    blocks that miss a part."""

    notes: list[Notes] = field(default_factory=list[Notes])
    decided: list[Decided] = field(default_factory=list[Decided])
    tasks: list[FoundTask] = field(default_factory=list[FoundTask])
    proposed: Sequence[Found] = ()
    failed: list[Block] = field(default_factory=list[Block])

    def add(self, part: Callable[[], None], block: Block) -> bool:
        try:
            part()
        except ReplyError as exc:
            log.warning("a part of the block at %d ms is missing: %s", block.start_ms, exc)
            if block not in self.failed:
                self.failed.append(block)
            return False
        return True


def _read_all(
    chat: Chat, blocks: Sequence[Block], timeline: Timeline, step: Callable[[], None]
) -> _Reading:
    names, look = timeline.names, SecondLook(chat, timeline)
    reading = _Reading(proposed=look.proposed)
    useful = False
    for block in blocks:
        parts: tuple[Callable[[], None], ...] = (
            lambda b=block: reading.decided.append(look.decisions(read_decisions(chat, b, names))),
            lambda b=block: reading.tasks.extend(look.tasks(read_tasks(chat, b, names))),
            lambda b=block: reading.notes.append(read_notes(chat, b, names)),
        )
        useful |= any([reading.add(part, block) for part in parts])
        step()
    if not useful:
        raise AppError("minutes_failed", "模型的回覆都無法使用，這次沒有整理出會議紀錄。")
    return reading


@dataclass(frozen=True, slots=True)
class _ByHand:
    """What the person wrote in the last minutes, and what they deleted. `points` come with the
    chapter they were in, and `summary` is None when the model wrote it."""

    decisions: tuple[Note, ...] = ()
    action_items: tuple[ActionItem, ...] = ()
    open_questions: tuple[Note, ...] = ()
    proposals: tuple[Note, ...] = ()
    points: tuple[tuple[Chapter, Note], ...] = ()
    summary: str | None = None
    removed: Removed = Removed()

    @classmethod
    def of(cls, keep: Minutes | None) -> _ByHand:
        if keep is None:
            return cls()
        return cls(
            tuple(item for item in keep.decisions if item.origin is Origin.USER),
            tuple(item for item in keep.action_items if item.origin is Origin.USER),
            tuple(item for item in keep.open_questions if item.origin is Origin.USER),
            tuple(item for item in keep.proposals if item.origin is Origin.USER),
            tuple(
                (chapter, point)
                for chapter in keep.chapters
                for point in chapter.points
                if point.origin is Origin.USER
            ),
            keep.summary if keep.summary_origin is Origin.USER else None,
            keep.removed,
        )

    def fresh_ids(self) -> Iterator[ItemId]:
        gone = self.removed
        items = (*self.decisions, *self.action_items, *self.open_questions, *self.proposals)
        items += (*gone.decisions, *gone.action_items, *gone.open_questions, *gone.proposals)
        items += gone.points
        taken = {item.id for item in items} | {point.id for _, point in self.points}
        return (each for n in itertools.count(1) if (each := ItemId(f"i{n}")) not in taken)


class _Assembly:
    """Makes one `Minutes` of what the blocks gave and what the person has written."""

    def __init__(
        self,
        transcript: Transcript,
        chat: Chat,
        keep: Minutes | None,
        step: Callable[[], None],
    ) -> None:
        self._transcript, self._chat, self._step = transcript, chat, step
        self._hand = _ByHand.of(keep)
        self._left = keep or Minutes("", Origin.MODEL, (), (), (), (), ())
        self._timeline = Timeline(transcript)
        self._judge = Judge(chat, self._timeline)

    def minutes(self, reading: _Reading) -> Minutes:
        decided, tasks = settle(reading.decided, reading.tasks, self._judge, self._timeline)
        questions = _distinct([item for each in reading.notes for item in each.questions])
        settled = [*(each.found for each in decided), *tasks]
        proposed = _distinct(self._still_open(reading.proposed, settled))
        self._step()

        hand = self._hand
        ids = hand.fresh_ids()
        decisions = [
            Note(next(ids), _decision_text(each), each.found.evidence, Origin.MODEL)
            for each in decided
            if not self._already(hand.decisions, each.found)
        ]
        action_items = [
            _action_item(next(ids), task)
            for task in tasks
            if not self._already(hand.action_items, task)
        ]
        open_questions = [
            Note(next(ids), item.text, item.evidence, Origin.MODEL)
            for item in questions
            if not self._already(hand.open_questions, item)
        ]
        settled_by_hand = (*hand.decisions, *hand.action_items)
        proposals = [
            Note(next(ids), item.text, item.evidence, Origin.MODEL)
            for item in proposed
            if not self._already((*settled_by_hand, *hand.proposals), item)
        ]
        gone = hand.removed
        left = self._left
        decisions = self._not_removed(decisions, gone.decisions, left.decisions)
        moved = (*gone.action_items, *gone.proposals)
        decisions = self._not_moved(decisions, moved, left.decisions)
        elsewhere = (*hand.action_items, *hand.proposals)
        decisions = self._not_elsewhere(decisions, elsewhere, left.decisions)
        decisions = [*hand.decisions, *decisions]
        action_items = self._not_removed(action_items, gone.action_items, left.action_items)
        moved = (*gone.decisions, *gone.proposals)
        action_items = self._not_moved(action_items, moved, left.action_items)
        elsewhere = (*hand.decisions, *hand.proposals)
        action_items = self._not_elsewhere(action_items, elsewhere, left.action_items)
        action_items = [*hand.action_items, *action_items]
        open_questions = self._not_removed(open_questions, gone.open_questions, left.open_questions)
        open_questions = [*hand.open_questions, *open_questions]
        proposals = self._not_removed(proposals, gone.proposals, left.proposals)
        moved = (*gone.decisions, *gone.action_items)
        proposals = self._not_moved(proposals, moved, left.proposals)
        proposals = [*hand.proposals, *proposals]
        decisions.sort(key=self._place)
        action_items.sort(key=self._place)
        open_questions.sort(key=self._place)
        proposals.sort(key=self._place)

        topics = [topic for each in reading.notes for topic in each.topics]
        grouped = group(self._chat, topics, self._timeline)
        chapters = self._chapters(grouped, hand, ids)
        self._step()

        summary = hand.summary
        if summary is None:
            summary = self._summary(chapters, decisions, open_questions)
        self._step()
        return Minutes(
            summary,
            Origin.MODEL if hand.summary is None else Origin.USER,
            tuple(chapters),
            tuple(decisions),
            tuple(action_items),
            tuple(open_questions),
            self._terms([term for each in reading.notes for term in each.terms]),
            gone,
            tuple(Span(block.start_ms, block.end_ms) for block in reading.failed),
            tuple(proposals),
        )

    def _still_open(self, proposed: Sequence[Found], settled: Sequence[Found]) -> list[Found]:
        """What was proposed and not settled at another place of the meeting, in the words a
        decision would have."""
        return [
            replace(item, text=_OPENING.sub("", item.text))
            for item in proposed
            if all(
                self._judge.compared(item, each) is Relation.OTHER
                for each in candidates(item, settled)
            )
        ]

    def _place(self, item: Note | ActionItem) -> int:
        return self._timeline.first(item.evidence)

    def _already(self, by_hand: Sequence[Note | ActionItem], item: Found) -> bool:
        """Whether the person's own list holds this matter. Where both point at the same lines,
        the person may have put a wrong date or name right, so a conflict is no new item."""

        def same(each: Found) -> bool:
            if likeness(item.text, each.text) > 0.7:
                return True
            relation = self._judge.compared(each, item)
            shared = bool(set(each.evidence) & set(item.evidence))
            return relation is Relation.SAME or (shared and relation is not Relation.OTHER)

        written = [Found(each.text, each.evidence) for each in by_hand]
        return any(same(each) for each in candidates(item, written))

    def _not_elsewhere(
        self, items: Sequence[Item], by_hand: Sequence[Note | ActionItem], left: Sequence[Item]
    ) -> list[Item]:
        """`items` without those the person has in another list, because they turned a decision into
        a task or back. When the model had the matter in both lists, the other is among those
        `left`."""

        def held(item: Item) -> bool:
            new = Found(item.text, item.evidence)
            if any(are_twins(new, Found(each.text, each.evidence)) for each in left):
                return False
            return self._already(by_hand, new)

        return [item for item in items if not held(item)]

    def _not_removed(
        self, items: Sequence[Item], removed: Sequence[Item], left: Sequence[Item]
    ) -> list[Item]:
        """`items` without those the person deleted from this list before. When the model had
        listed a matter twice and they `left` one of the two, only the same lines tell which."""

        def alike(item: Item, among: Sequence[Item]) -> list[Item]:
            return [
                e for e in among if likeness(item.text, e.text) == 1 and self._same_task(e, item)
            ]

        def deleted(item: Item) -> bool:
            gone = alike(item, removed)
            if alike(item, left):
                return any(each.evidence == item.evidence for each in gone)
            # An edit of the transcript may have taken all the lines of a deleted item away.
            if any(not e.evidence or set(e.evidence) & set(item.evidence) for e in gone):
                return True
            return self._written_again(item, removed, left)

        return [item for item in items if not deleted(item)]

    def _not_moved(
        self,
        items: Sequence[Item],
        removed: Sequence[Note | ActionItem],
        left: Sequence[Item],
    ) -> list[Item]:
        """`items` without those the person deleted from another list: the model may call one
        matter a decision in one run, and a task or a proposal in the next. When it was in both
        lists, the person deleted only one of the two, and the other is among those `left`."""

        def moved(item: Item) -> bool:
            new = Found(item.text, item.evidence)
            if any(are_twins(new, Found(each.text, each.evidence)) for each in left):
                return False
            return self._written_again(item, removed, left)

        return [item for item in items if not moved(item)]

    def _written_again(
        self, item: Item, removed: Sequence[Note | ActionItem], left: Sequence[Item]
    ) -> bool:
        """Whether `item` is one of `removed` in other words. To lose a new item that is true is
        worse than to show a deleted one again. So unlike `_already` this takes one that says
        another date, number or owner for a new one, and one that is no less like something the
        person `left` for that."""
        new, lines = Found(item.text, item.evidence), set(item.evidence)
        old = [
            Found(each.text, each.evidence)
            for each in removed
            if lines & set(each.evidence)
            and self._same_task(each, item)
            and not at_odds(each.text, item.text)
        ]
        kept = max(
            (likeness(item.text, e.text) for e in left if lines & set(e.evidence)), default=0
        )
        return any(
            self._judge.written_again(each, new)
            for each in candidates(new, old)
            if likeness(each.text, new.text) > kept
        )

    def _same_task(self, one: Note | ActionItem, other: Note | ActionItem) -> bool:
        """Whether nothing in who and when tells the two apart. The model may name the owner or the
        date in one run and leave it out in the next, or write a name for a speaker who has none."""
        first_due, second_due = _due(one), _due(other)
        if first_due and second_due and first_due != second_due:
            return False
        if not (isinstance(one, ActionItem) and isinstance(other, ActionItem)):
            return True
        if one.owner and other.owner:
            return one.owner == other.owner
        first, second = self._owner_name(one), self._owner_name(other)
        return first is None or second is None or first == second

    def _owner_name(self, item: ActionItem) -> str | None:
        """None too when the owner is a speaker nobody has named."""
        if item.owner is None:
            return item.owner_text
        return next((s.name for s in self._transcript.speakers if s.id == item.owner), None)

    def _chapters(
        self, topics: Sequence[Topic], hand: _ByHand, ids: Iterator[ItemId]
    ) -> list[Chapter]:
        timeline = self._timeline
        chapters: list[Chapter] = []
        by_hand = [point for _, point in hand.points]
        left = [point for chapter in self._left.chapters for point in chapter.points]
        for topic in topics:
            lines = [each for point in topic.points for each in point.evidence]
            points = [
                Note(next(ids), point.text, point.evidence, Origin.MODEL)
                for point in topic.points
                if not _repeats(point, by_hand)
            ]
            points = tuple(self._not_removed(points, hand.removed.points, left))
            chapters.append(
                Chapter(
                    next(ids), topic.title, timeline.start_ms(lines), timeline.end_ms(lines), points
                )
            )
        if not chapters:
            before = dict.fromkeys(chapter for chapter, _ in hand.points)
            chapters = [replace(chapter, id=next(ids), points=()) for chapter in before]
        chapters.sort(key=lambda chapter: chapter.start_ms)
        chapters = [
            replace(chapter, end_ms=max(chapter.start_ms, min(chapter.end_ms, after.start_ms)))
            for chapter, after in itertools.pairwise(chapters)
        ] + chapters[-1:]
        for old, point in hand.points:
            start = old.start_ms
            at = max(
                (n for n, chapter in enumerate(chapters) if chapter.start_ms <= start), default=0
            )
            chapters[at] = replace(chapters[at], points=(*chapters[at].points, point))
        return chapters

    def _summary(
        self,
        chapters: Sequence[Chapter],
        decisions: Sequence[Note],
        open_questions: Sequence[Note],
    ) -> str:
        return summarize(
            self._chat,
            [chapter.title for chapter in chapters],
            [item.text.partition(_REPLACING)[0] for item in decisions],
            [item.text for item in open_questions],
            [point.text for chapter in chapters for point in chapter.points[:3]],
        )

    def _terms(self, found: Sequence[tuple[str, str]]) -> tuple[Term, ...]:
        """Counted here, because a model cannot count. A word nobody said is left out."""
        terms: dict[str, Term] = {}
        for text, kind in found:
            lines = [
                (line.id, times)
                for line in self._transcript.utterances
                if (times := line.text.casefold().count(text.casefold()))
            ]
            if lines and text.casefold() not in terms:
                count = sum(times for _, times in lines)
                terms[text.casefold()] = Term(text, kind, count, lines[0][0])
        return tuple(sorted(terms.values(), key=lambda term: -term.count))


def _decision_text(decision: Decision) -> str:
    """The model may give the old decision the words of the new one, and then says nothing more."""
    texts = [
        each.text for each in decision.replaced if likeness(each.text, decision.found.text) < 1
    ]
    if not texts:
        return decision.found.text
    old = "」、「".join(texts)
    return f"{decision.found.text}{_REPLACING}{old}」）"


def _action_item(item_id: ItemId, task: FoundTask) -> ActionItem:
    return ActionItem(
        item_id,
        task.text,
        task.owner,
        task.owner_text,
        task.due,
        ActionStatus.OPEN,
        task.evidence,
        Origin.MODEL,
    )


def _due(item: Note | ActionItem) -> str | None:
    return _BEFORE.sub("", item.due) if isinstance(item, ActionItem) and item.due else None


def _distinct(items: Sequence[Found]) -> list[Found]:
    kept: list[Found] = []
    for item in items:
        if not any(likeness(item.text, each.text) > 0.6 for each in kept):
            kept.append(item)
    return kept


def _repeats(point: Found, by_hand: Sequence[Note]) -> bool:
    lines = set(point.evidence)
    return any(
        likeness(point.text, each.text) > (0.3 if lines & set(each.evidence) else 0.6)
        for each in by_hand
    )
