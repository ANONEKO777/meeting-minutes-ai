"""Write the parts that look at the whole meeting: chapters and the summary."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from backend.llm.client import Chat, Message, ReplyError, ask
from backend.minutes.extract import Topic
from backend.minutes.timeline import Timeline
from backend.minutes.wording import tidy

_CHAPTER_MS = 5 * 60_000
_FEWEST, _MOST = 4, 12
_POINTS_IN_CHAPTER = 8

_GROUP_SYSTEM = """你會拿到一場會議依時間排列的小主題。
把相鄰、談同一件事的小主題合併成章節，讓讀者能快速瀏覽。
每一章寫出 first（這一章第一個小主題的編號）和 title（15 個字以內的標題，使用台灣的繁體中文）。
第一章的 first 一定是 1，後面的 first 要越來越大。"""

_IN_SUMMARY = 7
_TITLES_IN_SUMMARY = 6

_PICK_SYSTEM = f"""你會拿到一場會議的紀錄，每一項前面有編號。
選出沒參加的人最需要知道的項目，最多 {_IN_SUMMARY} 項，把編號寫在 chosen。
優先選影響大的：日期、金額、方向、做或不做，還有重要但沒有結論的事。
細節、例行的事和開會流程不要選。"""


def _object(**fields: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def group(chat: Chat, topics: Sequence[Topic], timeline: Timeline) -> list[Topic]:
    """`topics` as chapters: in the order of the meeting, and not more than a reader can take in."""
    ordered = sorted(topics, key=lambda topic: timeline.first(topic.points[0].evidence))
    if not ordered:
        return []
    lines = [each for topic in ordered for point in topic.points for each in point.evidence]
    length = timeline.end_ms(lines) - timeline.start_ms(lines)
    most = min(_MOST, max(_FEWEST, round(length / _CHAPTER_MS)))
    if len(ordered) <= most:
        return ordered
    schema = _object(
        chapters={
            "type": "array",
            "minItems": 1,
            "maxItems": most,
            "items": _object(
                first={"type": "integer", "minimum": 1, "maximum": len(ordered)},
                title={"type": "string"},
            ),
        }
    )
    listed = "\n".join(f"{at}. {topic.title}" for at, topic in enumerate(ordered, 1))
    messages = (
        Message(role="system", content=_GROUP_SYSTEM),
        Message(role="user", content=f"最多分成 {most} 章。小主題：\n{listed}"),
    )

    def parse(reply: str) -> list[Topic]:
        try:
            rows = json.loads(reply)["chapters"]
            starts = [int(row["first"]) for row in rows]
            titles = [tidy(row["title"], listed) for row in rows]
        except (ValueError, KeyError, TypeError) as exc:
            raise ReplyError(f"格式不對（{exc!r}）") from exc
        if starts[:1] != [1] or starts != sorted(set(starts)) or starts[-1] > len(ordered):
            raise ReplyError(f"first 要從 1 開始並且越來越大，但收到 {starts}")
        return [
            Topic(title or ordered[first - 1].title, _points(ordered[first - 1 : last - 1]))
            for first, last, title in zip(
                starts, [*starts[1:], len(ordered) + 1], titles, strict=True
            )
        ]

    try:
        return ask(chat, messages, parse, schema=schema, max_tokens=900)
    except ReplyError:
        return ordered


def _points(topics: Sequence[Topic]) -> tuple[Any, ...]:
    """The first points of every topic, so that a long chapter still covers all of them."""
    each = max(1, _POINTS_IN_CHAPTER // len(topics))
    return tuple(point for topic in topics for point in topic.points[:each])


def summarize(
    chat: Chat,
    titles: Sequence[str],
    decisions: Sequence[str],
    questions: Sequence[str],
    points: Sequence[str],
) -> str:
    """The texts of checked items, put together here. The model only chooses among them, because a
    summary in its own words said things that no item held. `points` speak when nothing was
    decided."""
    settled = decisions or points
    items = [*settled, *questions]
    chosen = _pick(chat, items) if len(items) > _IN_SUMMARY else set(range(len(items)))
    main = [text for at, text in enumerate(settled) if at in chosen]
    asked = [text for at, text in enumerate(questions, len(settled)) if at in chosen]
    parts: list[str] = []
    if titles:
        more = f"等 {len(titles)} 個主題" if len(titles) > _TITLES_IN_SUMMARY else ""
        parts.append(f"這場會議談了{'、'.join(titles[:_TITLES_IN_SUMMARY])}{more}")
    if main:
        kind = "決議" if decisions else "重點"
        left_out = f"（共 {len(settled)} 項，這裡列出 {len(main)} 項）"
        parts.append(f"{kind}{left_out if len(main) < len(settled) else ''}：{_listed(main)}")
    if asked:
        parts.append(f"還沒有結論：{_listed(asked)}")
    return "".join(f"{part}。" for part in parts)


def _listed(texts: Sequence[str]) -> str:
    return "；".join(text.rstrip("。；，、？? ") for text in texts)


def _pick(chat: Chat, items: Sequence[str]) -> set[int]:
    number = {"type": "integer", "minimum": 1, "maximum": len(items)}
    schema = _object(
        chosen={"type": "array", "items": number, "minItems": 1, "maxItems": _IN_SUMMARY}
    )
    messages = (
        Message(role="system", content=_PICK_SYSTEM),
        Message(
            role="user", content="\n".join(f"{at}. {text}" for at, text in enumerate(items, 1))
        ),
    )

    def parse(reply: str) -> set[int]:
        try:
            return {int(number) - 1 for number in json.loads(reply)["chosen"]}
        except (ValueError, KeyError, TypeError) as exc:
            raise ReplyError(f"格式不對（{exc!r}）") from exc

    try:
        return ask(chat, messages, parse, schema=schema, max_tokens=150)
    except ReplyError:
        return set(range(_IN_SUMMARY))
