"""Which pairs of findings the app compares, and what the model says about them.

    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.pairs \
        ask <9b|27b> <folder> <meeting>...
    python -m scripts.m0.minutes.pairs show <folder> <meeting>...

`ask` reads each meeting and settles its findings. It stops after 13 minutes to let others have
the model, and goes on where it stopped when it is run again. `show` prints every pair that either
model was asked about once, without the answers, to be labelled. A meeting is a name `real.py`
knows, or `syn:<name>` for a synthetic one.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core.model import Transcript
from backend.llm.client import Chat, ReplyError
from backend.minutes.blocks import Names, cut
from backend.minutes.extract import Decided, Found, FoundTask, read_decisions, read_tasks
from backend.minutes.merge import Decision, Judge, Relation, settle
from backend.minutes.timeline import Timeline
from backend.minutes.writer import Limits
from scripts.m0.minutes import real
from scripts.m0.minutes.replay import MODELS, NotKept, model
from tests.minutes.eval.meetings import load, with_noise


@dataclass(frozen=True)
class Asked:
    """One question the app put to the model."""

    earlier: Found
    later: Found
    answer: str


def transcript(name: str) -> Transcript:
    if not name.startswith("syn:"):
        return real.transcript(name)
    synthetic, _, noise = name[4:].partition("+")
    meeting = load(synthetic)
    return (with_noise(meeting, int(noise)) if noise else meeting).transcript


def read(chat: Chat, said: Transcript) -> tuple[list[Decided], list[FoundTask]]:
    names, limits = Names(said.speakers), Limits()
    decided: list[Decided] = []
    tasks: list[FoundTask] = []
    for block in cut(said, limits.block_tokens, limits.overlap_tokens):
        try:
            decided.append(read_decisions(chat, block, names))
        except ReplyError:
            print("  a block without decisions")
        try:
            tasks.extend(read_tasks(chat, block, names))
        except ReplyError:
            print("  a block without tasks")
    return decided, tasks


class Listening(Judge):
    def __init__(self, chat: Chat, timeline: Timeline) -> None:
        super().__init__(chat, timeline)
        self.asked: list[Asked] = []

    def relation(self, earlier: Found, later: Found) -> Relation:
        answer = super().relation(earlier, later)
        self.asked.append(Asked(earlier, later, answer.value))
        return answer


def settled(
    chat: Chat, said: Transcript
) -> tuple[list[Decision], list[FoundTask], list[Asked], int]:
    timeline = Timeline(said)
    decided, tasks = read(chat, said)
    judge = Listening(chat, timeline)
    decisions, left = settle(decided, tasks, judge, timeline)
    listed = sum(len(each.decisions) for each in decided) + len(tasks)
    return decisions, left, judge.asked, listed


def ident(meeting: str, pair: Asked) -> str:
    """The same for both models when they wrote the same texts."""
    key = f"{meeting}|{pair.earlier.text}|{pair.later.text}"
    return hashlib.sha1(key.encode()).hexdigest()[:6]


def ask(name: str, folder: Path, meetings: Sequence[str]) -> int:
    with model(name, folder, live=True) as chat:
        for meeting in meetings:
            began, asked_before = chat.seconds, chat.asked
            try:
                decisions, tasks, asked, listed = settled(chat, transcript(meeting))
            except NotKept:
                print(f"out of time in {meeting}, run again")
                return 3
            found = {
                "decisions": [asdict(d) for d in decisions],
                "tasks": [asdict(t) for t in tasks],
            }
            out = folder / name / f"{Path(meeting.replace(':', '-')).name}.json"
            out.parent.mkdir(exist_ok=True)
            out.write_text(json.dumps(found, ensure_ascii=False, indent=1), "utf-8")
            merged = sum(pair.answer != Relation.OTHER.value for pair in asked)
            print(
                f"{meeting}: {listed} found, {len(decisions)}+{len(tasks)} left, "
                f"{len(asked)} pairs, {merged} not OTHER, {chat.seconds - began:.0f} s, "
                f"{chat.asked - asked_before} new answers",
                flush=True,
            )
    return 0


def pairs(folder: Path, meeting: str) -> dict[str, tuple[str, Asked]]:
    """Every pair of a meeting that either model was asked about, with that model's name."""
    found: dict[str, tuple[str, Asked]] = {}
    for name in MODELS:
        with model(name, folder, live=False) as chat:
            try:
                *_, asked, _ = settled(chat, transcript(meeting))
            except NotKept:
                print(f"  {name} has not finished {meeting}", file=sys.stderr)
                continue
        for pair in asked:
            found.setdefault(ident(meeting, pair), (name, pair))
    return found


def show(folder: Path, meetings: Sequence[str]) -> None:
    for meeting in meetings:
        said = transcript(meeting)
        timeline = Timeline(said)
        print(f"\n===== {Path(meeting).name}")
        for key, (_, pair) in sorted(pairs(folder, meeting).items()):
            print(f"\n## {key}")
            for title, item in (("前", pair.earlier), ("後", pair.later)):
                print(f"{title}：{item.text}")
                marked = {timeline.first((each,)) for each in item.evidence}
                near = {n + d for n in marked for d in (-1, 0, 1) if 0 <= n + d}
                for n in sorted(near):
                    if n < len(said.utterances):
                        line = timeline.names.said(said.utterances[n]).removeprefix("說話者 ")
                        print(f"   {'*' if n in marked else ' '}{n} {line[:150]}")


def score(folder: Path, labels: dict[str, str], meetings: Sequence[str], *, listed: bool) -> None:
    """What each model answered to its own questions, against the labels."""
    for name in MODELS:
        table: Counter[tuple[str, str]] = Counter()
        for meeting in meetings:
            with model(name, folder, live=False) as chat:
                try:
                    *_, asked, _ = settled(chat, transcript(meeting))
                except NotKept:
                    print(f"  {name} has not finished {meeting}")
                    continue
            for pair in asked:
                label = labels.get(ident(meeting, pair), "-")
                table[label, pair.answer] += 1
                wrong = label == "O" and pair.answer != Relation.OTHER.value
                missed = label in "SRC" and pair.answer == Relation.OTHER.value
                if listed and (wrong or missed):
                    print(f"  {label} {pair.answer} | {pair.earlier.text} | {pair.later.text}")
        print(name, "label:", {each: n for each, n in sorted(table.items())})


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    command, *rest = sys.argv[1:]
    if command == "ask":
        return ask(rest[0], Path(rest[1]), rest[2:])
    if command == "show":
        show(Path(rest[0]), rest[1:])
        return 0
    if command in ("score", "wrong"):
        rows = Path(rest[1]).read_text("utf-8").split("\n")
        labels = dict(row.split() for row in rows if row)
        score(Path(rest[0]), labels, rest[2:], listed=command == "wrong")
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    raise SystemExit(main())
