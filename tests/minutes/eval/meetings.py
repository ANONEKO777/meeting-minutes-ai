"""The synthetic meetings and their keys. Every meeting, name and company here is invented.

A line is `name：what was said`, and may end with tags such as `<A1 T2>` that the key refers to.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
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

FOLDER = Path(__file__).with_name("meetings")
_TAGS = re.compile(r"\s*<([^>]+)>$")
_MS_PER_CHAR = 220
_PAUSE_MS = 500


@dataclass(frozen=True)
class Expected:
    id: str
    patterns: list[str]
    text: str = ""
    owner: str | None = None
    owner_text: str | None = None
    owner_alt: str | None = None
    due: str | None = None
    due_ok: list[str] = field(default_factory=list[str])
    only: str | None = None
    kind: str = ""

    def named_in(self, text: str) -> bool:
        return all(re.search(pattern, text, re.IGNORECASE) for pattern in self.patterns)


@dataclass(frozen=True)
class Meeting:
    name: str
    title: str
    tuned_on: bool
    transcript: Transcript
    tags: dict[str, set[UtteranceId]]
    decisions: list[Expected]
    action_items: list[Expected]
    optional: list[Expected]
    traps: list[Expected]
    open_questions: list[Expected]

    @property
    def minutes_long(self) -> float:
        return self.transcript.utterances[-1].end_ms / 60_000


def _expected(row: dict[str, Any]) -> Expected:
    fields = {key: value for key, value in row.items() if key != "must"}
    return Expected(patterns=row["must"], **fields)


def load(name: str) -> Meeting:
    key = json.loads((FOLDER / f"{name}.key.json").read_text("utf-8"))
    speakers: dict[str, Speaker] = {}
    utterances: list[Utterance] = []
    tags: dict[str, set[UtteranceId]] = {}
    at_ms = 0
    for number, line in enumerate((FOLDER / f"{name}.txt").read_text("utf-8").splitlines(), 1):
        who, text = line.split("：", 1)
        if found := _TAGS.search(text):
            text = text[: found.start()]
            for tag in found[1].split():
                tags.setdefault(tag, set()).add(UtteranceId(f"u{number}"))
        if who not in speakers:
            n = len(speakers) + 1
            speakers[who] = Speaker(SpeakerId(f"s{n}"), f"說話者 {n}", who)
        end_ms = at_ms + _MS_PER_CHAR * len(text)
        utterances.append(
            Utterance(
                UtteranceId(f"u{number}"),
                at_ms,
                end_ms,
                speakers[who].id,
                text,
                Track.MIX,
                Origin.MODEL,
            )
        )
        at_ms = end_ms + _PAUSE_MS
    rows = {
        part: [_expected(row) for row in key[part]]
        for part in ("decisions", "action_items", "optional", "traps", "open_questions")
    }
    missing = {e.id for part in rows.values() for e in part} - set(tags)
    if missing - {e.id for e in rows["optional"]}:
        raise ValueError(f"{name}: the key names tags that no line has: {sorted(missing)}")
    return Meeting(
        name,
        key["title"],
        key["set"] == "dev",
        Transcript(tuple(speakers.values()), tuple(utterances)),
        tags,
        **rows,
    )


_SOUNDS_LIKE = [
    "在再", "的得", "做作", "他她", "事是", "已以", "時實", "因應", "那哪", "會匯", "要藥",
    "有又", "公工", "期其", "報抱", "測側", "名明", "單擔", "價架", "廠場", "排牌", "定訂",
    "班搬", "證正", "址只", "員圓", "修休", "量亮", "資知", "機基", "雲勻", "桌捉",
]  # fmt: skip
_WRONG = {a: b for a, b in (*_SOUNDS_LIKE, *(pair[::-1] for pair in _SOUNDS_LIKE))}


def with_noise(meeting: Meeting, seed: int = 7) -> Meeting:
    """As a recognizer might hear it: about 4 in 100 characters wrong, no punctuation, fillers,
    and one utterance in eight with no known speaker."""
    rng = random.Random(seed)

    def misheard(text: str) -> str:
        text = re.sub(r"[，。？！、「」；：]", "", text)
        text = "".join(_WRONG[c] if c in _WRONG and rng.random() < 0.35 else c for c in text)
        return rng.choice(["", "", "", "嗯", "那個", "就是"]) + text

    utterances = tuple(
        replace(
            line,
            text=misheard(line.text),
            speaker_id=None if rng.random() < 0.125 else line.speaker_id,
        )
        for line in meeting.transcript.utterances
    )
    return replace(
        meeting,
        name=f"{meeting.name}+noise",
        transcript=replace(meeting.transcript, utterances=utterances),
    )
