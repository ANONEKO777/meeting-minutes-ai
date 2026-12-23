"""Does the app list what nobody decided or took on, and does it miss what somebody did?

    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.firm \
        write <9b|27b> <folder> <tag> <meeting>...
    python -m scripts.m0.minutes.firm sheet <folder> <labels> <meeting>...
    python -m scripts.m0.minutes.firm table <folder> <labels> <truth> <meeting>...

`write` lets the code as it is now write the minutes and files them under `tag`, so that another
state of the code can be compared with it. `sheet` prints the decisions and tasks of every tag and
model that have no label yet, mixed and without saying who wrote them. A label is a line of
`<id> <F|S|G|W> [<truth id>,...]`: decided or taken on, only suggested, general talk or a question,
and wrong. `truth` lists what a meeting did settle, made from the transcript before any item was
seen, as lines of `<meeting> <truth id> must <lines> <text>`. `table` counts the items of each
label, the matters of `truth` that no decision or task covers, and the open questions
and proposals. A synthetic meeting is scored by its key.

A run stops after 13 minutes with code 3, and goes on where it stopped when it is started again.
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TypedDict

from backend.core.model import ActionItem, Minutes, Note, Transcript
from backend.minutes.writer import Limits, write_minutes
from scripts.m0.minutes.pairs import transcript
from scripts.m0.minutes.replay import NotKept, model
from tests.minutes.eval.meetings import load
from tests.minutes.eval.score import score

FIRM = "F"
_LABELS = (FIRM, "S", "G", "W", "?")


class Item(TypedDict):
    kind: str
    text: str
    who: str | None
    due: str | None
    lines: list[int]


class Written(TypedDict):
    seconds: float
    items: list[Item]
    key: dict[str, tuple[int, int, int]] | None
    """For a synthetic meeting: expected, found and not in the key, for each list."""


def _items(minutes: Minutes, said: Transcript) -> list[Item]:
    place = {line.id: n for n, line in enumerate(said.utterances)}
    names = {speaker.id: speaker.name or speaker.label for speaker in said.speakers}

    def item(kind: str, each: Note | ActionItem) -> Item:
        task = each if isinstance(each, ActionItem) else None
        owner = names[task.owner] if task and task.owner else task.owner_text if task else None
        lines = [place[line] for line in each.evidence]
        return Item(kind=kind, text=each.text, who=owner, due=task and task.due, lines=lines)

    return [
        *(item("決議", each) for each in minutes.decisions),
        *(item("待辦", each) for each in minutes.action_items),
        *(item("未決", each) for each in minutes.open_questions),
        *(item("提議", each) for each in minutes.proposals),
    ]


def _file(folder: Path, tag: str, name: str, meeting: str) -> Path:
    parent = folder / "out" / tag / name
    parent.mkdir(parents=True, exist_ok=True)
    return parent / f"{Path(meeting.replace(':', '-')).name}.json"


def write(name: str, folder: Path, tag: str, meetings: Sequence[str]) -> None:
    with model(name, folder, live=True) as chat:
        for meeting in meetings:
            began, asked = chat.seconds, chat.asked
            said = transcript(meeting)
            minutes = write_minutes(
                said,
                chat,
                keep=None,
                progress=lambda fraction: None,
                cancel=threading.Event(),
                limits=Limits(),
            )
            key = None
            if meeting.startswith("syn:"):
                scores = asdict(score(load(meeting[4:].partition("+")[0]), minutes))
                key = {
                    part: (each["expected"], len(each["found"]), _extra(each))
                    for part, each in scores.items()
                }
            items, seconds = _items(minutes, said), round(chat.seconds - began, 1)
            written = Written(seconds=seconds, items=items, key=key)
            file = _file(folder, tag, name, meeting)
            file.write_text(json.dumps(written, ensure_ascii=False, indent=1), "utf-8")
            kinds = Counter(item["kind"] for item in items)
            new = chat.asked - asked
            print(f"{meeting}: {dict(kinds)}, {seconds:.0f} s, {new} new answers", flush=True)


def _extra(each: dict[str, list[str]]) -> int:
    return len(each["repeated"]) + len(each["trapped"]) + len(each["invented"])


def _ident(meeting: str, item: Item) -> str:
    return hashlib.sha1(f"{Path(meeting).name}|{item['text']}".encode()).hexdigest()[:6]


def _runs(folder: Path, meeting: str) -> Iterator[tuple[str, str, Written]]:
    for file in sorted((folder / "out").glob(f"*/*/{Path(meeting.replace(':', '-')).name}.json")):
        yield file.parent.parent.name, file.parent.name, json.loads(file.read_text("utf-8"))


def _listed(written: Written) -> list[Item]:
    return [item for item in written["items"] if item["kind"] in ("決議", "待辦")]


def _labels(file: Path) -> dict[str, tuple[str, list[str]]]:
    rows = file.read_text("utf-8").splitlines() if file.exists() else []
    fields = [row.split() for row in rows if row.strip()]
    return {row[0]: (row[1], row[2].split(",") if len(row) > 2 else []) for row in fields}


def sheet(folder: Path, labels: Path, meetings: Sequence[str]) -> None:
    known = _labels(labels)
    for meeting in meetings:
        open_items = {
            key: item
            for *_, written in _runs(folder, meeting)
            for item in _listed(written)
            if (key := _ident(meeting, item)) not in known
        }
        print(f"\n===== {Path(meeting).name}: {len(open_items)} without a label")
        for key, item in sorted(open_items.items()):
            details = f"｜{item['who'] or '-'}｜{item['due'] or '-'}"
            print(f"{key} {item['text']}{details} {item['lines']}")


def table(folder: Path, labels: Path, truth: Path, meetings: Sequence[str]) -> None:
    known = _labels(labels)
    must: dict[str, set[str]] = {}
    for row in filter(None, truth.read_text("utf-8").splitlines()):
        meeting, ident, rank, *_ = row.split()
        if rank == "must":
            must.setdefault(meeting, set()).add(ident)
    sums: dict[tuple[str, str], Counter[str]] = {}
    for meeting in meetings:
        for tag, name, written in _runs(folder, meeting):
            count: Counter[str] = Counter()
            count["seconds"] = round(written["seconds"])
            if written["key"] is None:
                wanted, seen = must.get(Path(meeting).name, set[str]()), set[str]()
                for item in _listed(written):
                    label, covers = known.get(_ident(meeting, item), ("unlabelled", []))
                    count[label] += 1
                    seen.update(covers)
                count["missed"], count["must"] = len(wanted - seen), len(wanted)
                missed = " ".join(sorted(wanted - seen))
            else:
                for part, (expected, found, extra) in written["key"].items():
                    count[f"{part} found"], count[f"{part} extra"] = found, extra
                    count[f"{part} of"] = expected
                missed = ""
            kinds = Counter(item["kind"] for item in written["items"])
            count["open"], count["proposed"] = kinds["未決"], kinds["提議"]
            group = "synthetic" if written["key"] else "real"
            sums.setdefault((f"{name} {tag}", group), Counter()).update(count)
            print(f"{Path(meeting).name:24} {name:3} {tag:10} {_shown(count)} {missed}")
    print()
    for (who, group), count in sorted(sums.items()):
        print(f"{who:16} {group:9} {_shown(count)}")


def _shown(count: Counter[str]) -> str:
    if "must" not in count:
        return ", ".join(f"{key} {value}" for key, value in count.items())
    labels = [f"{key} {count[key]:>3}" for key in (*_LABELS, "unlabelled") if key in count]
    missed = f"missed {count['missed']}/{count['must']}"
    return f"{', '.join(labels)}; {missed}, open {count['open']}, proposed {count['proposed']}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    match sys.argv[1:]:
        case ["write", name, folder, tag, *meetings]:
            try:
                write(name, Path(folder), tag, meetings)
            except NotKept:
                print("out of time, run again")
                return 3
        case ["sheet", folder, labels, *meetings]:
            sheet(Path(folder), Path(labels), meetings)
        case ["table", folder, labels, truth, *meetings]:
            table(Path(folder), Path(labels), Path(truth), meetings)
        case _:
            raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
