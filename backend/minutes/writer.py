"""The `MinutesWriter` that runs a local model with llama-server."""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from backend.core.errors import AppError
from backend.core.model import (
    ActionItem,
    ActionStatus,
    Chapter,
    ItemId,
    Minutes,
    Note,
    Origin,
    Term,
    Transcript,
)
from backend.core.ports import Cancelled
from backend.llm.client import Chat, LlmError, ReplyError
from backend.llm.server import LlamaServer, LlamaSetup
from backend.minutes.blocks import Block, Names, cut
from backend.minutes.compose import group, summarize
from backend.minutes.extract import (
    Found,
    FoundTask,
    Matters,
    Notes,
    Topic,
    read_matters,
    read_notes,
)
from backend.minutes.merge import (
    Decision,
    Judge,
    Relation,
    candidates,
    settle_decisions,
    settle_tasks,
    still_standing,
)
from backend.minutes.timeline import Timeline
from backend.minutes.verify import second_look
from backend.minutes.wording import likeness

log = logging.getLogger(__name__)

GAP_TITLE = "這一段沒有整理成功"
_STEPS_AFTER_BLOCKS = 3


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
        reading = _read_all(chat, blocks, Names(transcript.speakers), step)
        return _Assembly(transcript, chat, keep, step).minutes(reading)
    except LlmError as exc:
        log.error("the language model stopped answering: %s", exc)
        raise AppError("llm_stopped", "整理會議紀錄的模型中途停止了，請再試一次。") from exc


@dataclass(slots=True)
class _Reading:
    """What all blocks gave. `failed` holds the blocks that miss a part."""

    notes: list[Notes] = field(default_factory=list[Notes])
    matters: list[Matters] = field(default_factory=list[Matters])
    failed: list[Block] = field(default_factory=list[Block])


def _read_all(
    chat: Chat, blocks: Sequence[Block], names: Names, step: Callable[[], None]
) -> _Reading:
    reading = _Reading()
    for block in blocks:
        try:
            reading.matters.append(read_matters(chat, block, names))
        except ReplyError as exc:
            log.warning("no decisions from the block at %d ms: %s", block.start_ms, exc)
            reading.failed.append(block)
        try:
            reading.notes.append(read_notes(chat, block, names))
        except ReplyError as exc:
            log.warning("no topics from the block at %d ms: %s", block.start_ms, exc)
            if block not in reading.failed:
                reading.failed.append(block)
        step()
    if not reading.notes and not reading.matters:
        raise AppError("minutes_failed", "模型的回覆都無法使用，這次沒有整理出會議紀錄。")
    return reading


class _Assembly:
    """Makes one `Minutes` of what the blocks gave and what the person has written."""

    def __init__(
        self,
        transcript: Transcript,
        chat: Chat,
        keep: Minutes | None,
        step: Callable[[], None],
    ) -> None:
        self._transcript, self._chat, self._keep, self._step = transcript, chat, keep, step
        self._timeline = Timeline(transcript)
        self._judge = Judge(chat, self._timeline)

    def minutes(self, reading: _Reading) -> Minutes:
        timeline, judge, keep = self._timeline, self._judge, self._keep
        withdrawn = [item for each in reading.matters for item in each.withdrawn]
        found_tasks = [item for each in reading.matters for item in each.tasks]
        found_decisions = [item for each in reading.matters for item in each.decisions]
        decided = settle_decisions(
            [item for item in found_decisions if not _is_a_task(item, found_tasks)], judge, timeline
        )
        standing = still_standing([each.found for each in decided], withdrawn, judge, timeline)
        decided = [each for each in decided if each.found in standing]
        meant = [second_look(self._chat, timeline, item) for item in found_tasks]
        tasks = settle_tasks([item for item in meant if item], judge, timeline)
        tasks = still_standing(
            tasks, [*withdrawn, *(each.found for each in decided)], judge, timeline
        )
        questions = _distinct([item for each in reading.notes for item in each.questions])
        self._step()

        user_notes = [n for n in keep.decisions if n.origin is Origin.USER] if keep else []
        user_tasks = [t for t in keep.action_items if t.origin is Origin.USER] if keep else []
        user_questions = [n for n in keep.open_questions if n.origin is Origin.USER] if keep else []
        user_points = (
            [(c, p) for c in keep.chapters for p in c.points if p.origin is Origin.USER]
            if keep
            else []
        )
        taken = {item.id for item in (*user_notes, *user_tasks, *user_questions)}
        taken |= {point.id for _, point in user_points}
        ids = _fresh_ids(taken)
        decisions = [
            *user_notes,
            *(
                Note(next(ids), _decision_text(each), each.found.evidence, Origin.MODEL)
                for each in decided
                if not self._written_by_hand(each.found, user_notes)
            ),
        ]
        action_items = [
            *user_tasks,
            *(
                _action_item(next(ids), task)
                for task in tasks
                if not self._written_by_hand(task, user_tasks)
            ),
        ]
        open_questions = [
            *user_questions,
            *(
                Note(next(ids), item.text, item.evidence, Origin.MODEL)
                for item in questions
                if not self._written_by_hand(item, user_questions)
            ),
        ]
        decisions.sort(key=self._place)
        action_items.sort(key=self._place)
        open_questions.sort(key=self._place)

        topics = group(self._chat, [t for each in reading.notes for t in each.topics], timeline)
        chapters = self._chapters(topics, reading.failed, user_points, ids)
        self._step()

        if keep and keep.summary_origin is Origin.USER:
            summary, origin = keep.summary, Origin.USER
        else:
            summary = self._summary(
                chapters, decisions, action_items, open_questions, reading.failed
            )
            origin = Origin.MODEL
        self._step()
        return Minutes(
            summary,
            origin,
            tuple(chapters),
            tuple(decisions),
            tuple(action_items),
            tuple(open_questions),
            self._terms([term for each in reading.notes for term in each.terms]),
        )

    def _place(self, item: Note | ActionItem) -> int:
        return self._timeline.first(item.evidence)

    def _written_by_hand(self, item: Found, by_hand: Sequence[Note | ActionItem]) -> bool:
        """Whether the person's own list already holds this matter."""
        written = [Found(each.text, each.evidence) for each in by_hand]
        return any(
            likeness(item.text, each.text) > 0.7
            or self._judge.relation(each, item) is not Relation.OTHER
            for each in candidates(item, written)
        )

    def _chapters(
        self,
        topics: Sequence[Topic],
        failed: Sequence[Block],
        user_points: Sequence[tuple[Chapter, Note]],
        ids: Iterator[ItemId],
    ) -> list[Chapter]:
        timeline = self._timeline
        chapters: list[Chapter] = []
        by_hand = [point for _, point in user_points]
        for topic in topics:
            lines = [each for point in topic.points for each in point.evidence]
            points = tuple(
                Note(next(ids), point.text, point.evidence, Origin.MODEL)
                for point in topic.points
                if not _repeats(point, by_hand)
            )
            chapters.append(
                Chapter(
                    next(ids), topic.title, timeline.start_ms(lines), timeline.end_ms(lines), points
                )
            )
        for block in failed:
            chapters.append(Chapter(next(ids), GAP_TITLE, block.start_ms, block.end_ms, ()))
        chapters.sort(key=lambda chapter: chapter.start_ms)
        chapters = [
            replace(chapter, end_ms=max(chapter.start_ms, min(chapter.end_ms, after.start_ms)))
            for chapter, after in itertools.pairwise(chapters)
        ] + chapters[-1:]
        for old, point in user_points:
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
        action_items: Sequence[ActionItem],
        open_questions: Sequence[Note],
        failed: Sequence[Block],
    ) -> str:
        titles = [chapter.title for chapter in chapters if chapter.title != GAP_TITLE]
        record = ["討論重點："]
        for chapter in chapters:
            record += [f"- {chapter.title}：{point.text}" for point in chapter.points[:3]]
        record += ["", "決議：", *(f"- {item.text}" for item in decisions)]
        live = [item for item in action_items if item.status is not ActionStatus.CANCELLED]
        record += ["", "待辦：", *(f"- {item.text}" for item in live)]
        record += ["", "還沒有結論：", *(f"- {item.text}" for item in open_questions)]
        text = summarize(self._chat, "\n".join(record))
        if text is None:
            text = f"這場會議談了{'、'.join(titles)}。"
            if decisions:
                text += f"決議：{'；'.join(item.text for item in decisions)}。"
        if failed:
            spans = "、".join(f"{_clock(b.start_ms)} 到 {_clock(b.end_ms)}" for b in failed)
            text += f"（{spans} 沒有整理成功，摘要不包含這些部分。）"
        return text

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


def _fresh_ids(taken: set[ItemId]) -> Iterator[ItemId]:
    return (each for n in itertools.count(1) if (each := ItemId(f"i{n}")) not in taken)


def _decision_text(decision: Decision) -> str:
    if not decision.replaced:
        return decision.found.text
    old = "」、「".join(each.text for each in decision.replaced)
    return f"{decision.found.text}（取代先前的「{old}」）"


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


def _is_a_task(decision: Found, tasks: Sequence[FoundTask]) -> bool:
    """The model sometimes lists who does what among the decisions as well."""
    lines = set(decision.evidence)
    return any(
        lines & set(task.evidence) and likeness(decision.text, task.text) >= 0.5 for task in tasks
    )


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


def _clock(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
