"""Ask about one task at a time, with only the lines around it in view.

Reading a whole block for everything at once, a small model takes a joke for a task and the person
who passes a message on for the one who does the work."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from backend.llm.client import Chat, Message, ReplyError, ask
from backend.minutes.extract import FoundTask, owner_of
from backend.minutes.timeline import Timeline

_LINES_BEFORE, _LINES_AFTER = 3, 2
_REPLY_TOKENS = 250
_MEANT = "認真"

_SYSTEM = f"""你要判斷會議裡提到的一件工作，說的人是不是認真的，以及最後由誰去做。
會議裡大多數的工作都是認真的，語氣輕鬆、簡短或客氣也算認真。
先在 why 用一句話說明，再在 who 寫真正要動手做這件事的人的名字，最後選 verdict。
who 不能寫「我」。請不在場的人做，who 就是那個不在場的人，不是去轉告的人。沒有人就寫 null。
verdict：
- 「{_MEANT}」：會後真的會有人去做。
- 「說笑」：內容誇張、不可能真的去做，或是大家在互相吐槽。
- 「沒有人做」：被問的人說沒辦法，也沒有別人接下來。"""

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "why": {"type": "string"},
        "who": {"type": ["string", "null"]},
        "verdict": {"enum": [_MEANT, "說笑", "沒有人做"]},
    },
    "required": ["why", "who", "verdict"],
    "additionalProperties": False,
}


def second_look(chat: Chat, timeline: Timeline, found: FoundTask) -> FoundTask | None:
    """`found`, with its owner put right, or None when nobody means to do it. It stays as it is
    when no reply was usable, because it has passed the first reading."""
    lines = timeline.around(found.evidence, _LINES_BEFORE, _LINES_AFTER)
    said = "\n".join(
        f"{'→ ' if line.id in found.evidence else ''}{timeline.names.said(line)}" for line in lines
    )
    messages = (
        Message(role="system", content=_SYSTEM),
        Message(role="user", content=f"逐字稿（→ 是相關的發言）：\n{said}\n\n工作：{found.text}"),
    )
    try:
        verdict, who = ask(
            chat, messages, _answer, schema=_SCHEMA, max_tokens=_REPLY_TOKENS, attempts=2
        )
    except ReplyError:
        return found
    if verdict != _MEANT:
        return None
    owner, owner_text = owner_of(who, lines, timeline.names)
    if owner is None and owner_text is None:
        return found
    return replace(found, owner=owner, owner_text=owner_text)


def _answer(reply: str) -> tuple[str, str | None]:
    try:
        answer = json.loads(reply)
        verdict, who = answer["verdict"], answer["who"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplyError(f"格式不對（{exc!r}）") from exc
    if verdict not in _SCHEMA["properties"]["verdict"]["enum"] or not isinstance(who, str | None):
        raise ReplyError("verdict 或 who 不對")
    return verdict, who
