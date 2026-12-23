"""A second look at each decision and task: did the meeting settle it, or only talk about it?

The model that lists a whole block takes suggestions for decisions. Asked about one item, with the
lines around it in view, it sees more of them, but also doubts some that were settled. So an item
is dropped only when the talk was about a habit or a question, and what one look calls settled and
the other a suggestion is shown as a proposal."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, TypeVar

from backend.llm.client import Chat, Message, ReplyError, ask
from backend.minutes.extract import Decided, Found, FoundTask, Tasks
from backend.minutes.timeline import Timeline

F = TypeVar("F", bound=Found)

_BEFORE, _AFTER = 3, 5
_LINE_CHARS = 400
_FILLER = re.compile(r"[對嗯好行是的吧啊呃哦]|\W")
_WORDS = 4
"""A quote with fewer characters than this beside the fillers agrees to nothing in particular:
people say 「對對對」 to show that they listen."""


class _Stage(StrEnum):
    SETTLED = "說定了"
    TAKEN = "有人要做"
    PROPOSED = "只是提議"
    HABIT = "平常的做法"
    ASKED = "在發問"


_SYSTEM = """你會拿到會議裡的一件事，和談到這件事的逐字稿。判斷會議上對這件事談到什麼程度。

- 「說定了」：主持人、主管或負責的人說要這樣做，或有人提出後別人同意。
  包括規定、日期、數量、人選和選擇。
- 「有人要做」：有人說自己或自己的部門會去做，或主持人、主管交代某人、某部門或大家去做。
- 「只是提議」：有人說「可以」「最好」「希望」「是不是」這樣做，
  但負責的人沒有說要做，別人也沒有同意。
- 「平常的做法」：在說做事、待客的道理，提醒大家盡責、小心，或說明現況和已經在做的事。
- 「在發問」：在問別人情況，或舉例可以問客人什麼。

一個人長長地說自己部門的安排，或主管說「一定要」「我們會」，就算沒有人回答，也是說定了或有人要做。
先在 quote 照抄別人同意、主持人交代或本人答應的那句話，沒有就寫空字串。再選 stage。
不確定就選「說定了」。"""
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "quote": {"type": "string"},
        "stage": {"enum": [each.value for each in _Stage]},
    },
    "required": ["quote", "stage"],
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class _Look:
    stage: _Stage
    quoted: bool
    """Whether the model could point at words that settle the matter."""

    @property
    def firm(self) -> bool:
        return self.stage in (_Stage.SETTLED, _Stage.TAKEN)


def _parse(reply: str) -> _Look:
    try:
        doc = json.loads(reply)
        return _Look(_Stage(doc["stage"]), len(_FILLER.sub("", doc["quote"])) >= _WORDS)
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"stage 不對（{exc!r}）") from exc


class SecondLook:
    """`proposed` collects what somebody brought up and nobody settled."""

    def __init__(self, chat: Chat, timeline: Timeline) -> None:
        self._chat, self._timeline = chat, timeline
        self.proposed: list[Found] = []

    def decisions(self, listed: Decided) -> Decided:
        self.proposed += listed.undecided
        firm = self._firm(listed.decisions)
        doubted = self._firm_after_all(listed.doubted, propose=True)
        return replace(listed, decisions=(*firm, *doubted), doubted=(), undecided=())

    def tasks(self, listed: Tasks) -> list[FoundTask]:
        """A suggestion from the list of tasks is no proposal: there are too many small ones."""
        return [*self._firm(listed.taken), *self._firm_after_all(listed.doubted, propose=False)]

    def _firm(self, items: Sequence[F]) -> list[F]:
        kept: list[F] = []
        for item in items:
            look = self._look(item)
            if look.firm:
                kept.append(item)
            elif look.stage is _Stage.PROPOSED:
                self.proposed.append(item)
        return kept

    def _firm_after_all(self, items: Sequence[F], *, propose: bool) -> list[F]:
        kept: list[F] = []
        for item in items:
            look = self._look(item)
            if look.firm and look.quoted:
                kept.append(item)
            elif propose and look.stage is _Stage.PROPOSED:
                self.proposed.append(item)
        return kept

    def _look(self, item: Found) -> _Look:
        timeline, marked = self._timeline, set(item.evidence)
        said = "\n".join(
            f"{'→' if line.id in marked else '　'}{timeline.names.said(line)[:_LINE_CHARS]}"
            for line in timeline.around(item.evidence, _BEFORE, _AFTER)
        )
        asked = f"這件事：{item.text}\n\n逐字稿（→ 是談到這件事的話）：\n{said}"
        messages = (
            Message(role="system", content=_SYSTEM),
            Message(role="user", content=asked),
        )
        try:
            return ask(self._chat, messages, _parse, schema=_SCHEMA, max_tokens=250, attempts=2)
        except ReplyError:
            return _Look(_Stage.SETTLED, quoted=False)
