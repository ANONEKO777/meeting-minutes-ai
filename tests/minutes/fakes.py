"""A stand-in for the model. It answers by what a request asks for, and reads the line numbers and
item texts out of the request, as the model does."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from backend.core.model import (
    Origin,
    Speaker,
    SpeakerId,
    Track,
    Transcript,
    Utterance,
    UtteranceId,
)
from backend.llm.client import Message

NAMES = {"s1": "美玲", "s2": "志豪", "s3": "林雅婷"}
Answer = Mapping[str, Any] | str


def meeting(*lines: tuple[str | None, str]) -> Transcript:
    """Utterances `u1`, `u2` and so on, each ten seconds long."""
    return Transcript(
        tuple(Speaker(SpeakerId(key), f"說話者 {key[1:]}", name) for key, name in NAMES.items()),
        tuple(
            Utterance(
                UtteranceId(f"u{n}"),
                (n - 1) * 10_000,
                n * 10_000,
                SpeakerId(who) if who else None,
                text,
                Track.MIX,
                Origin.MODEL,
            )
            for n, (who, text) in enumerate(lines, 1)
        ),
    )


def decision(
    text: str, *evidence: int, status: str = "拍板", quote: str | None = None
) -> dict[str, Any]:
    row = {"evidence": list(evidence), "outcome": "", "status": status, "text": text}
    return row if quote is None else {**row, "quote": quote}


def task(
    text: str,
    *evidence: int,
    owner: str | None = None,
    due: str | None = None,
    status: str = "本人答應",
) -> dict[str, Any]:
    return {
        "evidence": list(evidence),
        "outcome": "",
        "status": status,
        "owner": owner,
        "due": due,
        "text": text,
    }


def matters(
    decisions: Sequence[Any] = (), tasks: Sequence[Any] = (), withdrawn: Sequence[Any] = ()
) -> dict[str, Any]:
    return {
        "decisions": list(decisions),
        "action_items": list(tasks),
        "withdrawn": list(withdrawn),
    }


def notes(
    *topics: tuple[str, Sequence[tuple[str, Sequence[int]]]],
    questions: Sequence[tuple[str, Sequence[int]]] = (),
    terms: Sequence[str] = (),
) -> dict[str, Any]:
    def rows(items: Sequence[tuple[str, Sequence[int]]]) -> list[dict[str, Any]]:
        return [{"text": text, "evidence": list(lines)} for text, lines in items]

    return {
        "topics": [{"title": title, "points": rows(points)} for title, points in topics],
        "open_questions": rows(questions),
        "terms": [{"text": text, "kind": "術語"} for text in terms],
    }


class FakeModel:
    """`matters` answers both the decisions and the tasks request of a block, and `notes` the third,
    block by block; the last answer repeats. Without
    `notes` each block gets one topic that points at its last line. `chosen` answers which items go
    into the summary of a meeting with many, and `kind` what a matter in both lists is. `taken_back`
    answers whether the talk takes an earlier matter back, and `change` names what a relation
    changed, which else is the whole text. `stage` answers how far the meeting went with an item,
    and which words settled it."""

    def __init__(
        self,
        matters: Sequence[Answer] = (),
        notes: Sequence[Answer] = (),
        relation: Callable[[str, str], str] = lambda earlier, later: "都算數",
        chosen: Answer = '{"chosen": [1]}',
        kind: str = "待辦",
        taken_back: bool = True,
        change: tuple[str, str] | None = None,
        stage: Callable[[str], tuple[str, str]] = lambda item: ("說定了", "就這樣決定了"),
    ) -> None:
        self._decisions, self._tasks = list(matters), list(matters)
        self._notes = list(notes)
        self._relation, self._chosen, self._kind = relation, chosen, kind
        self._taken_back, self._change, self._stage = taken_back, change, stage
        self.requests: list[str] = []

    def __call__(
        self,
        messages: Sequence[Message],
        *,
        schema: Mapping[str, Any],
        max_tokens: int,
        temperature: float,
    ) -> str:
        asked = messages[1]["content"]
        self.requests.append(asked)
        parts = schema["properties"]
        if "decisions" in parts:
            answer: Answer = _next(self._decisions) if self._decisions else matters()
            answer = _with_quotes(answer, asked)
        elif "action_items" in parts:
            answer = _next(self._tasks) if self._tasks else matters()
            answer = _with_quotes(answer, asked)
        elif "topics" in parts:
            answer = _next(self._notes) if self._notes else _one_topic(asked)
            answer = _with_quotes(answer, asked)
        elif "relation" in parts:
            earlier, later = re.findall(r"^[前後]者：(.*)$", asked, re.MULTILINE)
            old, new = self._change or (earlier, later)
            relation = self._relation(earlier, later)
            answer = {"why": "", "relation": relation, "old": old, "new": new}
        elif "stage" in parts:
            stage, quote = self._stage(re.findall(r"^這件事：(.*)$", asked, re.MULTILINE)[0])
            answer = {"quote": quote, "stage": stage}
        elif "同一項" in parts.get("answer", {}).get("enum", ()):
            deleted, new = re.findall(r"^(?:刪掉的|新的)：(.*)$", asked, re.MULTILINE)
            again = self._relation(deleted, new) == "重複"
            answer = {"why": "", "answer": "同一項" if again else "不同項"}
        elif "answer" in parts:
            answer = {"quote": "", "answer": "推翻" if self._taken_back else "沒有推翻"}
        elif "kind" in parts:
            answer = {"why": "", "kind": self._kind}
        elif "chapters" in parts:
            answer = {"chapters": [{"first": 1, "title": "全部"}]}
        else:
            answer = self._chosen
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


def _next(answers: list[Any]) -> Any:
    return answers.pop(0) if len(answers) > 1 else answers[0]


def _with_quotes(answer: Answer, asked: str) -> Answer:
    """Items that a test gives no quote copy the first line they point at."""
    if isinstance(answer, str):
        return answer
    said = dict(re.findall(r"^\[(\d+)\] [^：]*：(.*)$", asked, re.MULTILINE))

    def quoted(row: dict[str, Any]) -> dict[str, Any]:
        first = next(iter(row["evidence"]), 0)
        return {"quote": said.get(str(first), ""), **row}

    lists = {"decisions", "action_items", "withdrawn", "open_questions"} & answer.keys()
    filled = {name: [quoted(row) for row in answer[name]] for name in lists}
    if "topics" in answer:
        filled["topics"] = [
            {**topic, "points": [quoted(row) for row in topic["points"]]}
            for topic in answer["topics"]
        ]
    return {**answer, **filled}


def _one_topic(asked: str) -> dict[str, Any]:
    number, text = re.findall(r"^\[(\d+)\] [^：]*：(.*)$", asked, re.MULTILINE)[-1]
    return notes(("主題", [(text, [int(number)])]))
