"""Write the parts that look at the whole meeting: chapters and the summary."""

from __future__ import annotations

import json
import re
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

_SUMMARY_SYSTEM = """你是會議紀錄員，使用台灣的繁體中文和台灣用語。
根據下面整理好的紀錄，寫 3 到 5 句的會議摘要，讓沒參加的人知道談了什麼、決定了什麼、還有什麼沒解決。
只能寫紀錄裡有的事。人名、數字和日期照抄，不能推算。不要逐條列出待辦。"""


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


_FIGURE = re.compile(r"\d+|[A-Za-z][A-Za-z0-9]+|[零一二三四五六七八九十百千萬兩]{2,}")


def summarize(chat: Chat, record: str) -> str | None:
    """A summary of `record`, which holds checked items only. None when no reply kept to it."""

    def parse(reply: str) -> str:
        try:
            text = tidy(json.loads(reply)["summary"], record)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ReplyError(f"格式不對（{exc!r}）") from exc
        if not text:
            raise ReplyError("摘要是空的")
        known = record.casefold()
        if strange := [f for f in _FIGURE.findall(text) if f.casefold() not in known]:
            raise ReplyError(f"紀錄裡沒有這些數字或名稱：{'、'.join(strange)}")
        return text

    messages = (
        Message(role="system", content=_SUMMARY_SYSTEM),
        Message(role="user", content=record),
    )
    try:
        schema = _object(summary={"type": "string"})
        return ask(chat, messages, parse, schema=schema, max_tokens=700)
    except ReplyError:
        return None
