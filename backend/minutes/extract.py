"""Read one block with the model and keep only what the block supports."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from backend.core.model import SpeakerId, Utterance, UtteranceId
from backend.llm.client import Chat, Message, ReplyError, ask
from backend.minutes.blocks import NOBODY, Block, Names
from backend.minutes.figures import figures, unsaid
from backend.minutes.wording import pairs, tidy

log = logging.getLogger(__name__)

R = TypeVar("R")

NOTES_TOKENS = 3600
DECISIONS_TOKENS = 3600
TASKS_TOKENS = 3600
_AGREED = "拍板"
_TAKEN = ("本人答應", "主持人指派")
_UNDECIDED = "還沒決定"
_DOUBTED = ("只是建議", "平常的做法")
_TERM_KINDS = {"人名": "person", "組織": "organization", "產品": "product", "術語": "term"}
_LONGEST_TERM = 24
_QUOTED = 0.6
"""The share of a quote's character pairs that its line must hold. Not all of them, because the
model corrects a misheard word as it copies."""
_REACH = 5
"""How many lines from its quote an item may point at."""
_SUBJECT_REACH = 10
_ADDED_DAY = re.compile(r"[（(](?:週|星期|禮拜)([一二三四五六日天])[）)]")


@dataclass(frozen=True, slots=True)
class Found:
    """A checked item: every line in `evidence` was in the block, in the order of the meeting."""

    text: str
    evidence: tuple[UtteranceId, ...]


@dataclass(frozen=True, slots=True)
class FoundTask(Found):
    owner: SpeakerId | None
    owner_text: str | None
    due: str | None


@dataclass(frozen=True, slots=True)
class Topic:
    title: str
    points: tuple[Found, ...]


@dataclass(frozen=True, slots=True)
class Notes:
    """What a block talks about."""

    topics: tuple[Topic, ...]
    questions: tuple[Found, ...]
    terms: tuple[tuple[str, str], ...]
    """The words and their kind."""


@dataclass(frozen=True, slots=True)
class Decided:
    """What a block settles, and what it takes back of something settled before. `doubted` is what
    the model called a suggestion or a habit, and `undecided` what was left for later."""

    decisions: tuple[Found, ...]
    withdrawn: tuple[Found, ...]
    doubted: tuple[Found, ...] = ()
    undecided: tuple[Found, ...] = ()


@dataclass(frozen=True, slots=True)
class Tasks:
    """What somebody takes on, and what the model called a suggestion or a habit."""

    taken: tuple[FoundTask, ...]
    doubted: tuple[FoundTask, ...] = ()


_SYSTEM = """你是細心的會議紀錄員，使用台灣的繁體中文和台灣用語。
你會拿到一段會議逐字稿，每一行是「[行號] 說話者：內容」，最後是你的任務。
只能寫逐字稿裡真的說過的事，不能推測，不能補充。
逐字稿可能有辨識錯誤的字，請依上下文理解。
每一項都要在 evidence 列出支持它的行號，選最關鍵的 1 到 5 行。
沒有的項目就給空的清單，不要硬湊。"""

_NOTES_TASK = """任務：整理這一段談了什麼。

topics：依時間順序列出主題，每個主題有 12 個字以內的標題，和 1 到 4 個重點。
先在 quote 照抄最能說明這個重點的一句話，再寫 text。
text 把它寫成一句紀錄，讓沒參加的人看得懂。盡量用原話的字詞，數字照抄原話的寫法，
說清楚講的是什麼東西，去掉「好」「那就」「我覺得」這類口語。不要寫成問句，也不要用「我」「你」「這個」。
原話沒有說到的比較、原因、影響和結論都不能加。
不要寫成「某某詢問」「某某表示」。寒暄和玩笑不要寫。

open_questions：談到了，但到這一段結束都沒有答案的事，例如「再想想」「下次再談」「問過才決定」。
quote 照抄說之後再決定的那一句話。
text 用一個問句寫還沒決定的是什麼事，讓沒參加的人看得懂，例如「停車位怎麼分配？」。
已經有結論的不要寫，已經有人回答的問題也不要寫。

terms：專有名詞，例如人名、公司、產品、技術名詞，照抄逐字稿的寫法。一般的詞不要寫。"""

_DECISIONS_TASK = """任務：找出這一段的決議，依時間順序列出。

decisions：大家對「怎麼做」的結論，例如選哪一個、日期、金額、做或不做、保留或取消。
一項只寫一件事。先說好、後來又改掉的事，只寫最後的版本，quote 也抄最後的那一句。照這個順序寫：
quote 照抄拍板的那一句話，evidence 寫那句話和相關發言的行號，
outcome 寫誰提出、別人怎麼回應、最後的結果，再選 status：
- 「拍板」：主持人或負責的人說要這樣做，或有人提出後別人同意。
- 「還沒決定」：說之後再決定，或大家意見不同。
- 「只是建議」：說「可以」「最好」「希望」「是不是」，但負責的人沒有說要這樣做，別人也沒有同意。
- 「平常的做法」：在說做事、待客的道理，或提醒大家盡責、小心、做好本來的工作。
- 「被否決」：提出後被拒絕。
- 「只是派工作」：內容是某人要去做某件事。
- 「只是報告」：說明現況、數字或目標，沒有做選擇。
text 用一句話寫最後的結論，讓沒參加的人看得懂，包含對象、數字和日期，數字照抄。

withdrawn：這一段明白取消了「更早之前」決定或指派的事。
quote 照抄取消的那句話，text 寫被取消的是什麼。沒有就留空。"""

_TASKS_TASK = """任務：找出這一段的待辦，也就是會後要有人去做的事，依時間順序列出。

action_items：從第一行看到最後一行，每當有人答應或被指派去做一件事，就寫一項。
一個人做一件事是一項，同一件事不要重複寫。
只是在說道理、提醒大家小心、問別人情況、說明現況的話不是待辦，不要寫進來。
照這個順序寫：
quote 照抄答應或指派的那一句話，evidence 寫那句話和相關發言的行號，
outcome 寫這句話是誰說的、要誰去做、那個人怎麼回答，再選 status：
- 「本人答應」：負責的人說自己或自己的部門會去做，或被點名後說好。
- 「主持人指派」：主持人或主管交代某個人、某部門或某種職務的人去做，例如「總機要記下來電」
  「你回去把報表改好」。那個人沒有拒絕，或不在場。
- 「只是建議」：說「可以」「最好」「希望」「是不是」，覺得別人可以做，
  但不是自己要做，也不是主管在交代。
- 「平常的做法」：在說做事、待客的道理，或提醒大家盡責、小心、做好本來的工作。
- 「只是發問」：在問別人情況，或舉例可以問客人什麼。
- 「推掉」：被問的人說沒辦法、沒空。如果改由別人做，別人要另外寫一項。
- 「開玩笑」：說笑、誇張、不可能真的去做的事，例如「那我乾脆睡公司好了」「好啊，棉被你自己帶」。
- 「沒人接」：沒有人答應。
owner 寫真正要去做這件事的人的名字，不能寫「我」或「你」。
請不在場的人做，owner 就是那個不在場的人，不是去轉告的人。沒有人就寫 null。
due 照抄逐字稿裡說的期限，例如「下週三」，一個字都不能改，也不能換算成日期。沒有說就寫 null。
text 用一句話寫要做什麼，不用寫人名和期限。"""


def _object(**fields: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def _rows(most: int, **fields: Any) -> dict[str, Any]:
    return {"type": "array", "maxItems": most, "items": _object(**fields)}


_TEXT = {"type": "string"}
_MAYBE = {"type": ["string", "null"]}


def _evidence(count: int) -> dict[str, Any]:
    number = {"type": "integer", "minimum": 1, "maximum": count}
    return {"type": "array", "items": number, "minItems": 1, "maxItems": 6}


def _notes_schema(count: int) -> dict[str, Any]:
    evidence = _evidence(count)
    return _object(
        topics=_rows(8, title=_TEXT, points=_rows(5, quote=_TEXT, evidence=evidence, text=_TEXT)),
        open_questions=_rows(8, quote=_TEXT, evidence=evidence, text=_TEXT),
        terms=_rows(15, text=_TEXT, kind={"enum": list(_TERM_KINDS)}),
    )


def _decisions_schema(count: int) -> dict[str, Any]:
    evidence = _evidence(count)
    status = {
        "enum": [
            _AGREED,
            _UNDECIDED,
            *_DOUBTED,
            "被否決",
            "只是派工作",
            "只是報告",
        ]
    }
    return _object(
        decisions=_rows(
            15, quote=_TEXT, evidence=evidence, outcome=_TEXT, status=status, text=_TEXT
        ),
        withdrawn=_rows(5, quote=_TEXT, evidence=evidence, text=_TEXT),
    )


def _tasks_schema(count: int) -> dict[str, Any]:
    return _object(
        action_items=_rows(
            20,
            quote=_TEXT,
            evidence=_evidence(count),
            outcome=_TEXT,
            status={"enum": [*_TAKEN, *_DOUBTED, "只是發問", "推掉", "開玩笑", "沒人接"]},
            owner=_MAYBE,
            due=_MAYBE,
            text=_TEXT,
        )
    )


def _messages(block: Block, names: Names, task: str) -> tuple[Message, ...]:
    """The task comes last, so the server reads the lines once for all of them."""
    rows = [f"[{at}] {names.said(line)}" for at, line in enumerate(block.shown, 1)]
    split = len(block.before)
    parts: list[str] = []
    if split:
        parts += ["前一段的結尾，已經整理過，只用來理解上下文：", *rows[:split], ""]
    parts += ["要整理的逐字稿：", *rows[split:], "", task]
    return (
        Message(role="system", content=_SYSTEM),
        Message(role="user", content="\n".join(parts)),
    )


_DENIAL = re.compile(r"不(?!過|同|錯|斷)|沒|無|未(?!來)|別(?!人|的|家)")


def _denies(text: str) -> bool:
    return bool(_DENIAL.search(text))


class _Reader:
    """Turns one reply into checked items. A reply of the wrong form is a `ReplyError`. An item the
    block does not support is left out."""

    def __init__(self, block: Block, names: Names) -> None:
        self._shown = block.shown
        self._new = {line.id for line in block.lines}
        self._names = names
        self._spoken = "\n".join(names.said(line) for line in block.shown)

    def notes(self, reply: str) -> Notes:
        def read(doc: dict[str, Any]) -> Notes:
            topics = [
                Topic(self._text(row["title"]), tuple(self._items(row["points"], anaphora=False)))
                for row in doc["topics"]
            ]
            return Notes(
                tuple(topic for topic in topics if topic.title and topic.points),
                tuple(self._items(doc["open_questions"])),
                tuple(self._terms(doc["terms"])),
            )

        notes = _parsed(reply, read)
        if not notes.topics:
            raise ReplyError("topics 至少要有一個主題，重點的 evidence 要寫對行號")
        return notes

    def decided(self, reply: str) -> Decided:
        def read(doc: dict[str, Any]) -> Decided:
            def of(*statuses: str) -> tuple[Found, ...]:
                return tuple(self._items(r for r in doc["decisions"] if r["status"] in statuses))

            withdrawn = tuple(self._items(doc["withdrawn"]))
            return Decided(of(_AGREED), withdrawn, of(*_DOUBTED), of(_UNDECIDED))

        return _parsed(reply, read)

    def tasks(self, reply: str) -> Tasks:
        """A small model can fall into a loop and list the same tasks again and again."""

        def read(doc: dict[str, Any]) -> Tasks:
            def of(*statuses: str) -> tuple[FoundTask, ...]:
                rows = (row for row in doc["action_items"] if row["status"] in statuses)
                return tuple(dict.fromkeys(self._tasks(rows)))

            return Tasks(of(*_TAKEN), of(*_DOUBTED))

        return _parsed(reply, read)

    def _text(self, value: str) -> str:
        """A model likes to work out the day of the week, and gets it wrong."""

        def said(day: re.Match[str]) -> str:
            return day[0] if re.search(f"(?:週|星期|禮拜){day[1]}", self._spoken) else ""

        return _ADDED_DAY.sub(said, tidy(value, self._spoken))

    def _items(self, rows: Any, *, anaphora: bool = True) -> list[Found]:
        return [
            Found(self._text(row["text"]), tuple(line.id for line in lines))
            for row in rows
            if (lines := self._support(row, anaphora=anaphora))
        ]

    def _support(self, row: dict[str, Any], *, anaphora: bool = True) -> list[Utterance]:
        """The lines that hold up an item, or none when it has to be left out.

        A small model counts lines badly but copies words well. So the lines are those around
        the one that holds the quote, and an item whose quote nobody said is dropped. The
        previous block has already reported what only its lines support.

        With `anaphora`, 「這個先放著」 is enough when a line shortly before says what 「這個」 is.
        A decision needs that. A point can be left out, so its own lines have to carry it.
        """
        shown = self._shown
        text = self._text(row["text"])
        numbers: set[int] = {n for n in row["evidence"] if type(n) is int and 1 <= n <= len(shown)}
        at = self._place(row["quote"])
        numbers = {at, *(n for n in numbers if abs(n - at) <= _REACH)} if at else set[int]()
        numbers = self._with_figures(text, numbers)
        if not any(self._speaks_of(text, n) for n in numbers):
            subject = self._subject(text, min(numbers)) if numbers and anaphora else None
            numbers = {subject, *numbers} if subject else set[int]()
        lines = [shown[n - 1] for n in sorted(numbers)]
        if not (text and any(line.id in self._new for line in lines)):
            log.info("left out an item without support")
            return []
        if _denies(text) and not _denies(self._said(numbers, 2)):
            log.info("left out an item that denies what nobody denied")
            return []
        return lines

    def _with_figures(self, text: str, numbers: set[int]) -> set[int]:
        """`numbers` with the nearest lines that say the figures `numbers` lacks. None at all when
        a figure of `text` is nowhere in the block."""
        if not numbers:
            return numbers
        for figure in unsaid(text, self._said(numbers)):
            holding = [
                n
                for n, line in enumerate(self._shown, 1)
                if figure in figures(line.text) or figure / 10_000 in figures(line.text)
            ]
            if not holding:
                log.info("left out an item with a figure nobody said")
                return set()
            numbers = {*numbers, min(holding, key=lambda n: min(abs(n - m) for m in numbers))}
        return numbers

    def _said(self, numbers: set[int], around: int = 0) -> str:
        return "\n".join(
            self._shown[n - 1].text
            for n in range(1, len(self._shown) + 1)
            if any(abs(n - m) <= around for m in numbers)
        )

    def _subject(self, text: str, first: int) -> int | None:
        before = range(first - 1, max(0, first - 1 - _SUBJECT_REACH), -1)
        return next((n for n in before if self._speaks_of(text, n)), None)

    def _speaks_of(self, text: str, number: int) -> bool:
        """The name of who speaks does not count: every claim about a person would pass."""
        return bool(pairs(text) & pairs(self._shown[number - 1].text))

    def _place(self, quote: str) -> int | None:
        """The number of the line that says `quote`."""
        wanted = pairs(self._text(quote))
        shares = [len(wanted & pairs(line.text)) / len(wanted or {""}) for line in self._shown]
        best = max(shares)
        return shares.index(best) + 1 if best >= _QUOTED else None

    def _tasks(self, rows: Any) -> list[FoundTask]:
        found: list[FoundTask] = []
        for row in rows:
            if not (lines := self._support(row)):
                continue
            owner, owner_text = self._owner(row["owner"], lines)
            found.append(
                FoundTask(
                    self._text(row["text"]),
                    tuple(line.id for line in lines),
                    owner,
                    owner_text,
                    self._due(row["due"], lines),
                )
            )
        return found

    def _owner(
        self, value: str | None, lines: Sequence[Utterance]
    ) -> tuple[SpeakerId | None, str | None]:
        """The speaker `value` names, or `value` itself for somebody they spoke of. A name nobody
        said is no owner."""
        name = self._text(value or "")
        if name in ("", NOBODY, "null"):
            return None, None
        if name == "我":
            speakers = {line.speaker_id for line in lines if "我" in line.text}
            return (speakers.pop() if len(speakers) == 1 else None), None
        if (speaker := self._names.find(name)) is not None:
            return speaker, None
        return None, name if name in self._spoken else None

    def _due(self, value: str | None, lines: Sequence[Utterance]) -> str | None:
        due = self._text(value or "")
        return due if due and any(due in line.text for line in lines) else None

    def _terms(self, rows: Any) -> list[tuple[str, str]]:
        return [
            (text, _TERM_KINDS[row["kind"]])
            for row in rows
            if 1 < len(text := " ".join(row["text"].split())) <= _LONGEST_TERM
        ]


def _parsed(reply: str, read: Callable[[dict[str, Any]], R]) -> R:
    try:
        return read(json.loads(reply))
    except ValueError as exc:
        raise ReplyError(f"不是完整的 JSON（{exc}）") from exc
    except (KeyError, TypeError, AttributeError) as exc:
        raise ReplyError(f"缺少欄位或型別不對（{exc!r}）") from exc


def read_notes(chat: Chat, block: Block, names: Names) -> Notes:
    """Raises `ReplyError` when no reply was usable."""
    return ask(
        chat,
        _messages(block, names, _NOTES_TASK),
        _Reader(block, names).notes,
        schema=_notes_schema(len(block.shown)),
        max_tokens=NOTES_TOKENS,
    )


def read_decisions(chat: Chat, block: Block, names: Names) -> Decided:
    """Raises `ReplyError` when no reply was usable."""
    return ask(
        chat,
        _messages(block, names, _DECISIONS_TASK),
        _Reader(block, names).decided,
        schema=_decisions_schema(len(block.shown)),
        max_tokens=DECISIONS_TOKENS,
    )


def read_tasks(chat: Chat, block: Block, names: Names) -> Tasks:
    """Raises `ReplyError` when no reply was usable."""
    return ask(
        chat,
        _messages(block, names, _TASKS_TASK),
        _Reader(block, names).tasks,
        schema=_tasks_schema(len(block.shown)),
        max_tokens=TASKS_TOKENS,
    )
