"""Invented pairs of findings with a known relation, half of them changes and half look-alikes.

A pair starts with `# id | dev or held | O, S, R or C | earlier | later`. The lines below are
the transcript, and `<1>` or `<2>` marks those that hold up the earlier or the later finding. O is
two matters that both hold, S the same one, R a later that replaces the earlier, C one that calls
it off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from backend.core.model import (
    Origin,
    Speaker,
    SpeakerId,
    Track,
    Transcript,
    Utterance,
    UtteranceId,
)
from backend.minutes.extract import Found

FILE = Path(__file__).with_name("relations.txt")
_MARK = re.compile(r"<([12])>$")


@dataclass(frozen=True)
class Case:
    id: str
    tuned_on: bool
    label: str
    earlier: Found
    later: Found
    transcript: Transcript


def cases() -> list[Case]:
    return [_case(part) for part in FILE.read_text("utf-8").split("# ")[1:]]


def _case(part: str) -> Case:
    head, *rows = part.strip().split("\n")
    name, group, label, *texts = (each.strip() for each in head.split("|"))
    speakers: dict[str, Speaker] = {}
    lines: list[Utterance] = []
    marked: dict[str, list[UtteranceId]] = {"1": [], "2": []}
    for n, row in enumerate(rows):
        who, text = row.split("：", 1)
        speaker = speakers.setdefault(who, Speaker(SpeakerId(who), who, who))
        if mark := _MARK.search(text):
            marked[mark[1]].append(UtteranceId(f"u{n}"))
        said = _MARK.sub("", text)
        start = n * 5000
        lines.append(
            Utterance(
                UtteranceId(f"u{n}"), start, start + 4000, speaker.id, said, Track.MIX, Origin.MODEL
            )
        )
    earlier, later = (
        Found(text, tuple(marked[mark])) for text, mark in zip(texts, "12", strict=True)
    )
    transcript = Transcript(tuple(speakers.values()), tuple(lines))
    return Case(name, group == "dev", label, earlier, later, transcript)
