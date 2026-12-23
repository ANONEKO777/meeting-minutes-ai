"""Judge by hand without knowing which model wrote what.

    python scripts/m0/minutes/blind.py show <kind> <meeting> <run folder>...
    python scripts/m0/minutes/blind.py tally <kind> <labels file> <run folder>...

`kind` is summary, decisions, action_items, open_questions or points. `show` mixes what all the
runs wrote and prints each text once, under an id made from the text alone. The labels file has
lines `<meeting> <id> <label>`. A text without a label counts as right.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from tests.minutes.eval.meetings import load


def texts(
    minutes: dict[str, Any], kind: str, names: dict[str, str | None]
) -> list[tuple[str, Any]]:
    if kind == "summary":
        return [(s, ()) for s in re.split(r"(?<=[。；])", minutes["summary"]) if s.strip()]
    if kind == "points":
        return [(p["text"], p["evidence"]) for c in minutes["chapters"] for p in c["points"]]
    if kind == "action_items":
        return [
            (f"{names.get(t['owner']) or t['owner_text']}｜{t['text']}｜{t['due']}", t["evidence"])
            for t in minutes[kind]
        ]
    return [(item["text"], item["evidence"]) for item in minutes[kind]]


def ident(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:5]


def written(folder: Path, meeting: str, kind: str) -> list[tuple[str, Any]]:
    path = folder / f"{meeting}.json"
    names = {str(s.id): s.name for s in load(meeting.split("+")[0]).transcript.speakers}
    return texts(json.loads(path.read_text("utf-8")), kind, names) if path.exists() else []


def show(kind: str, meeting: str, folders: list[Path]) -> None:
    lines = {str(u.id): u.text for u in load(meeting.split("+")[0]).transcript.utterances}
    pool = {text: evidence for each in folders for text, evidence in written(each, meeting, kind)}
    for text in sorted(pool, key=ident):
        print(ident(text), text)
        for each in pool[text]:
            print("        ", each, lines[each])


def tally(kind: str, labels: Path, folders: list[Path]) -> None:
    given: dict[tuple[str, str], str] = {}
    for line in labels.read_text("utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            meeting, key, label = line.split()[:3]
            given[meeting, key] = label
    for folder in folders:
        meetings = {meeting for meeting, _ in given}
        found = [(m, ident(text)) for m in sorted(meetings) for text, _ in written(folder, m, kind)]
        counts = Counter(given.get(each, "ok") for each in found)
        print(f"{folder.parent.name}/{folder.name}: {len(found)} texts, {dict(counts)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    command, kind, third, *rest = sys.argv[1:]
    if command == "show":
        show(kind, third, [Path(each) for each in rest])
    else:
        tally(kind, Path(third), [Path(each) for each in rest])
