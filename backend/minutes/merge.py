"""Bring the findings of all blocks together: one item for each matter, and only what still holds
at the end of the meeting."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, TypeVar

from backend.llm.client import Chat, Message, ReplyError, ask
from backend.minutes.extract import Decided, Found, FoundTask
from backend.minutes.timeline import Timeline
from backend.minutes.wording import likeness

F = TypeVar("F", bound=Found)

_WORTH_ASKING = 0.16
_WORTH_ASKING_SAME_LINES = 0.06
_ASKED_FOR_EACH = 3
_TWINS = 0.4


class Relation(StrEnum):
    SAME = "同一件事"
    REPLACES = "後者改掉前者"
    CANCELS = "後者取消前者"
    OTHER = "不同的事"


_SYSTEM = """你要比較同一場會議裡先後出現的兩項紀錄，判斷它們的關係：

- 「同一件事」：說的是同一個決定或同一件工作，只是寫法或詳細程度不同，內容沒有衝突。
- 「後者改掉前者」：同一個主題，但是後者的結論不一樣，前者因此不算數。
  例如日期、人選、數量或做法改了。
- 「後者取消前者」：後者說前者不用做了，或不算數了。
- 「不同的事」：各自獨立，兩項都成立。主題相近但談的是不同的東西，也算不同的事。

先在 why 用一句話說明，再選 relation。不確定就選「不同的事」。"""

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"why": {"type": "string"}, "relation": {"enum": [r.value for r in Relation]}},
    "required": ["why", "relation"],
    "additionalProperties": False,
}

_TASK = "待辦"
_KIND_SYSTEM = f"""你會拿到會議裡的一件事和相關的逐字稿，判斷它在會議紀錄裡是哪一種：

- 「決議」：大家選定或同意的結果，例如選哪一個、日期、金額、規則、做或不做。話說定了就成立。
- 「{_TASK}」：會後要有某個人動手去做的事，例如寫、改、問、申請、準備。

先在 why 用一句話說明，再選 kind。"""
_KIND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"why": {"type": "string"}, "kind": {"enum": ["決議", _TASK]}},
    "required": ["why", "kind"],
    "additionalProperties": False,
}


class Judge:
    """Asks the model how two items relate, with the lines both came from in view."""

    def __init__(self, chat: Chat, timeline: Timeline) -> None:
        self._chat, self._timeline = chat, timeline

    def relation(self, earlier: Found, later: Found) -> Relation:
        parts = [
            f"{title}：{item.text}\n逐字稿：\n{self._timeline.quote(item.evidence)}"
            for title, item in (("前者", earlier), ("後者", later))
        ]
        messages = (
            Message(role="system", content=_SYSTEM),
            Message(role="user", content="\n\n".join(parts)),
        )
        try:
            return ask(self._chat, messages, _relation, schema=_SCHEMA, max_tokens=200, attempts=2)
        except ReplyError:
            return Relation.OTHER

    def is_task(self, decision: Found, task: Found) -> bool:
        """Which of the two one matter is, when the model listed it as both."""
        lines = self._timeline.ordered(decision.evidence + task.evidence)
        asked = f"這件事：{decision.text}\n也有人寫成：{task.text}"
        messages = (
            Message(role="system", content=_KIND_SYSTEM),
            Message(role="user", content=f"{asked}\n逐字稿：\n{self._timeline.quote(lines)}"),
        )
        try:
            return ask(self._chat, messages, _is_task, schema=_KIND_SCHEMA, max_tokens=200)
        except ReplyError:
            return True


def _is_task(reply: str) -> bool:
    try:
        return json.loads(reply)["kind"] == _TASK
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"kind 不對（{exc!r}）") from exc


def _relation(reply: str) -> Relation:
    try:
        return Relation(json.loads(reply)["relation"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"relation 不對（{exc!r}）") from exc


def candidates(item: Found, others: Sequence[F]) -> list[F]:
    """Those of `others` that might be about the same matter as `item`, the likeliest first."""
    lines = set(item.evidence)

    def alike(other: F) -> float:
        value = likeness(item.text, other.text)
        shared = bool(lines & set(other.evidence))
        return value if value >= (_WORTH_ASKING_SAME_LINES if shared else _WORTH_ASKING) else 0.0

    ranked = sorted(others, key=alike, reverse=True)
    return [other for other in ranked[:_ASKED_FOR_EACH] if alike(other)]


@dataclass(slots=True)
class Decision:
    """A decision that holds, with those it replaced."""

    found: Found
    replaced: list[Found] = field(default_factory=list[Found])


def settle(
    decided: Sequence[Decided], tasks: Sequence[FoundTask], judge: Judge, timeline: Timeline
) -> tuple[list[Decision], list[FoundTask]]:
    """What holds at the end of the meeting, of what all blocks gave."""
    withdrawn = [item for each in decided for item in each.withdrawn]
    listed, tasks = sort_out([item for each in decided for item in each.decisions], tasks, judge)
    decisions = settle_decisions(listed, judge, timeline)
    standing = still_standing([each.found for each in decisions], withdrawn, judge, timeline)
    decisions = [each for each in decisions if each.found in standing]
    takebacks = [*withdrawn, *(each.found for each in decisions)]
    settled = settle_tasks(tasks, judge, timeline)
    return decisions, still_standing(settled, takebacks, judge, timeline)


def settle_decisions(found: Sequence[Found], judge: Judge, timeline: Timeline) -> list[Decision]:
    """The decisions that hold at the end. One that replaces another keeps the evidence of both."""
    held: list[Decision] = []
    for later in sorted(found, key=lambda item: timeline.last(item.evidence)):
        current = Decision(later)
        for earlier in candidates(later, [each.found for each in held]):
            relation = judge.relation(earlier, later)
            if relation is Relation.OTHER:
                continue
            old = next(each for each in held if each.found is earlier)
            held.remove(old)
            if relation is not Relation.SAME:
                current.replaced += [*old.replaced, earlier]
            else:
                current.replaced += old.replaced
            both = timeline.ordered(current.found.evidence + earlier.evidence)
            current.found = replace(current.found, evidence=both)
        held.append(current)
    return held


def sort_out(
    decisions: Sequence[Found], tasks: Sequence[FoundTask], judge: Judge
) -> tuple[list[Found], list[FoundTask]]:
    """Each matter in one of the two lists only."""
    kept: list[Found] = []
    left = list(tasks)
    for decision in decisions:
        lines = set(decision.evidence)
        twin = next(
            (
                task
                for task in left
                if lines & set(task.evidence) and likeness(decision.text, task.text) >= _TWINS
            ),
            None,
        )
        if twin is None:
            kept.append(decision)
        elif not judge.is_task(decision, twin):
            kept.append(decision)
            left.remove(twin)
    return kept, left


def settle_tasks(found: Sequence[FoundTask], judge: Judge, timeline: Timeline) -> list[FoundTask]:
    held: list[FoundTask] = []
    for later in sorted(found, key=lambda item: timeline.last(item.evidence)):
        current = later
        for earlier in candidates(later, held):
            relation = judge.relation(earlier, later)
            if relation is Relation.OTHER:
                continue
            if relation is Relation.SAME and _two_people(earlier, current):
                continue
            held.remove(earlier)
            current = replace(
                current,
                evidence=timeline.ordered(current.evidence + earlier.evidence),
                **_filled(earlier, current),
            )
        held.append(current)
    return held


def _two_people(one: FoundTask, other: FoundTask) -> bool:
    first, second = (one.owner or one.owner_text), (other.owner or other.owner_text)
    return first is not None and second is not None and first != second


def _filled(earlier: FoundTask, later: FoundTask) -> dict[str, Any]:
    """What the later mention leaves out, the earlier one may have said."""
    fields: dict[str, Any] = {"due": later.due or earlier.due}
    if later.owner is None and later.owner_text is None:
        fields |= {"owner": earlier.owner, "owner_text": earlier.owner_text}
    return fields


def still_standing(
    items: Sequence[F], takebacks: Sequence[Found], judge: Judge, timeline: Timeline
) -> list[F]:
    """`items` without those that something said later takes back."""
    standing = list(items)
    for takeback in takebacks:
        said_before = [
            item
            for item in standing
            if timeline.last(item.evidence) < timeline.first(takeback.evidence)
        ]
        for item in candidates(takeback, said_before):
            if judge.relation(item, takeback) in (Relation.CANCELS, Relation.REPLACES):
                standing.remove(item)
    return standing
