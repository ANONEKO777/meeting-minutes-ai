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
from backend.minutes.wording import likeness, pairs

F = TypeVar("F", bound=Found)

_WORTH_ASKING = 0.16
_WORTH_ASKING_SAME_LINES = 0.06
_ASKED_FOR_EACH = 3
_TWINS = 0.4


class Relation(StrEnum):
    SAME = "重複"
    REPLACES = "改掉"
    CANCELS = "取消"
    OTHER = "都算數"


_SYSTEM = """你會拿到同一場會議裡先後說到的兩項紀錄，判斷說了後者以後，前者還算不算數。

- 「都算數」：兩項可以同時照做。後者是另一件事，或是在前者之外再加上的做法。
  對象、產品、部門、客群、時段或步驟不同，都是這一種，主題相近也一樣。
- 「重複」：兩項是同一個決定或同一件工作，後者只是換個說法、再說一次，或補上細節。
  只留後者，不會少掉任何一件事。
- 「改掉」：兩項回答同一個問題，但是答案不同，只能照其中一項做。
  例如日期、人選、數量或選的東西換成另一個。
- 「取消」：後者說前者不用做了。

逐字稿的一段話常常講好幾件事，只比較兩項紀錄寫的事。
先在 why 用一句話說明兩項各是什麼事、能不能同時照兩項做，再選 relation。
選「改掉」時，在 old 照抄前者被換掉的那幾個字，在 new 照抄後者換成的那幾個字。
其他情形 old 和 new 都寫空字串。
不確定就選「都算數」。"""
_TEXT = {"type": "string"}
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "why": _TEXT,
        "relation": {"enum": [each.value for each in Relation]},
        "old": _TEXT,
        "new": _TEXT,
    },
    "required": ["why", "relation", "old", "new"],
    "additionalProperties": False,
}
_IN_TEXT = 0.6
"""The share of the character pairs of `old` and `new` that the items must hold."""

_OVERTURNED = "推翻"
_OVERTURNED_SYSTEM = f"""你會拿到會議裡先前說定的一件事，和後來的一段逐字稿。
判斷後來這段話有沒有推翻先前說定的事。

- 「{_OVERTURNED}」：有人說先前的不行、不要了，或明白換成另一個日期、人選、數量或選擇。
  照先前說的去做就錯了。
- 「沒有推翻」：後來這段話是再加上別的做法、談別的對象，或只是再說一次。照先前說的去做沒有錯。

先在 quote 照抄推翻它的那句話，沒有就寫空字串。再選 answer。不確定就選「沒有推翻」。"""
_OVERTURNED_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"quote": _TEXT, "answer": {"enum": [_OVERTURNED, "沒有推翻"]}},
    "required": ["quote", "answer"],
    "additionalProperties": False,
}
_LATER_CHARS = 600

_AGAIN = "同一項"
_AGAIN_SYSTEM = f"""使用者刪掉了會議紀錄裡的一項。重新整理後又寫出一項，\
判斷新的這一項是不是刪掉的那一項換個說法。

- 「{_AGAIN}」：兩項講的是同一個決定、同一件工作或同一個問題。用字、語氣或詳細程度不同，都算同一項。
- 「不同項」：新的一項是另一件事，或同一件事但結論不同，例如做變成不做，\
或日期、人選、數量、選的東西換了。

逐字稿的一段話常常講好幾件事，只比較兩項紀錄寫的事。
先在 why 用一句話說明兩項各是什麼事，再選 answer。不確定就選「不同項」。"""
_AGAIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"why": _TEXT, "answer": {"enum": [_AGAIN, "不同項"]}},
    "required": ["why", "answer"],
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
        """What `later` does to `earlier`. To hide a decision that holds is worse than to list an
        outdated one, so `earlier` is only gone when the talk itself takes it back as well."""
        relation = self.compared(earlier, later)
        gone = relation in (Relation.REPLACES, Relation.CANCELS)
        return Relation.OTHER if gone and not self._overturned(earlier, later) else relation

    def compared(self, earlier: Found, later: Found) -> Relation:
        """How the two texts relate, whatever anybody meant to change."""
        messages = (
            Message(role="system", content=_SYSTEM),
            Message(role="user", content=self._both(前者=earlier, 後者=later)),
        )

        def parse(reply: str) -> Relation:
            return _relation(reply, earlier.text, later.text)

        try:
            return ask(self._chat, messages, parse, schema=_SCHEMA, max_tokens=250, attempts=2)
        except ReplyError:
            return Relation.OTHER

    def written_again(self, deleted: Found, new: Found) -> bool:
        """Whether `new` is what the person deleted, in other words. Not `compared`: that asks what
        still holds, so it takes an item that says more for the same, and says nothing useful
        about open questions."""
        messages = (
            Message(role="system", content=_AGAIN_SYSTEM),
            Message(role="user", content=self._both(刪掉的=deleted, 新的=new)),
        )
        try:
            return ask(
                self._chat,
                messages,
                _is_again,
                schema=_AGAIN_SCHEMA,
                max_tokens=200,
                attempts=2,
            )
        except ReplyError:
            return False

    def _both(self, **items: Found) -> str:
        return "\n\n".join(
            f"{title}：{item.text}\n逐字稿：\n{self._timeline.quote(item.evidence)}"
            for title, item in items.items()
        )

    def _overturned(self, earlier: Found, later: Found) -> bool:
        """The text of `later` is not shown: the model that wrote it may have put a contrast into
        it that nobody made."""
        timeline = self._timeline
        since = [each for each in later.evidence if each not in earlier.evidence]
        said = "\n".join(map(timeline.names.said, timeline.around(since or later.evidence, 1, 1)))
        asked = (
            f"先前說定的事：{earlier.text}\n當時的逐字稿：\n{timeline.quote(earlier.evidence)}\n\n"
            f"後來的逐字稿：\n{said[-_LATER_CHARS:]}"
        )
        messages = (
            Message(role="system", content=_OVERTURNED_SYSTEM),
            Message(role="user", content=asked),
        )
        try:
            return ask(
                self._chat,
                messages,
                _is_overturned,
                schema=_OVERTURNED_SCHEMA,
                max_tokens=200,
                attempts=2,
            )
        except ReplyError:
            return False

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


def _relation(reply: str, earlier: str, later: str) -> Relation:
    """A change has to name what it changed. One that only adds to the old words is a detail."""
    try:
        doc = json.loads(reply)
        relation, old, new = Relation(doc["relation"]), pairs(doc["old"]), pairs(doc["new"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ReplyError(f"relation 不對（{exc!r}）") from exc
    if relation is not Relation.REPLACES:
        return relation
    if not (_holds(earlier, old) and _holds(later, new)):
        return Relation.OTHER
    return Relation.SAME if old <= new else Relation.REPLACES


def _holds(text: str, words: set[str]) -> bool:
    return bool(words) and len(words & pairs(text)) >= _IN_TEXT * len(words)


def _is_overturned(reply: str) -> bool:
    try:
        return json.loads(reply)["answer"] == _OVERTURNED
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"answer 不對（{exc!r}）") from exc


def _is_again(reply: str) -> bool:
    try:
        return json.loads(reply)["answer"] == _AGAIN
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"answer 不對（{exc!r}）") from exc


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
        twin = next((task for task in left if are_twins(decision, task)), None)
        if twin is None:
            kept.append(decision)
        elif not judge.is_task(decision, twin):
            kept.append(decision)
            left.remove(twin)
    return kept, left


def are_twins(decision: Found, task: Found) -> bool:
    """Whether they look like one matter that the model put in both lists."""
    shared = set(decision.evidence) & set(task.evidence)
    return bool(shared) and likeness(decision.text, task.text) >= _TWINS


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
