"""Which pairs of findings the app compares, and how well it judges them.

    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.pairs \
        collect <9b|27b> <folder> <meeting>...
    python -m scripts.m0.minutes.pairs show <folder> <meeting>...
    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.pairs \
        judge <9b|27b> <folder> <labels> <meeting>...
    python -m scripts.m0.minutes.pairs wrong <9b|27b> <folder> <labels> <meeting>...

`collect` reads each meeting, settles its findings and files the pairs the app asked about. `show`
prints the filed pairs without the answers, to be labelled in a file of `<id> <O|S|R|C|?>` lines.
`judge` puts every labelled pair to the judge as it is now, whoever asked about it first. `wrong`
prints the same table from the answers on file, with the pairs that were judged wrong.

A run stops after 13 minutes with code 3 to let others have the model, and goes on where it
stopped when it is started again. A meeting is a name `real.py` knows, `syn:<name>` for a synthetic
one, or `invented:dev` and `invented:held` for the labelled pairs of `relations.txt`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypedDict

from backend.core.model import Transcript, UtteranceId
from backend.llm.client import Chat, ReplyError
from backend.minutes.blocks import Names, cut
from backend.minutes.extract import Decided, Found, FoundTask, read_decisions, read_tasks
from backend.minutes.firm import SecondLook
from backend.minutes.merge import Judge, Relation, settle
from backend.minutes.timeline import Timeline
from backend.minutes.writer import Limits
from scripts.m0.minutes import real
from scripts.m0.minutes.replay import NotKept, model
from tests.minutes.eval.meetings import load, with_noise
from tests.minutes.eval.relations import cases

_BORDERLINE = "?"
_LABELS = {
    Relation.OTHER: "O",
    Relation.SAME: "S",
    Relation.REPLACES: "R",
    Relation.CANCELS: "C",
}


class Pair(TypedDict):
    """`earlier` and `later` are a text and the lines it came from."""

    by: str
    earlier: tuple[str, list[str]]
    later: tuple[str, list[str]]


@dataclass(frozen=True)
class Question:
    label: str
    earlier: Found
    later: Found
    timeline: Timeline


def transcript(name: str) -> Transcript:
    if not name.startswith("syn:"):
        return real.transcript(name)
    synthetic, _, noise = name[4:].partition("+")
    meeting = load(synthetic)
    return (with_noise(meeting, int(noise)) if noise else meeting).transcript


def read(chat: Chat, said: Transcript) -> tuple[list[Decided], list[FoundTask]]:
    names, limits = Names(said.speakers), Limits()
    look = SecondLook(chat, Timeline(said))
    decided: list[Decided] = []
    tasks: list[FoundTask] = []
    for block in cut(said, limits.block_tokens, limits.overlap_tokens):
        try:
            decided.append(look.decisions(read_decisions(chat, block, names)))
        except ReplyError:
            print("  a block without decisions")
        try:
            tasks.extend(look.tasks(read_tasks(chat, block, names)))
        except ReplyError:
            print("  a block without tasks")
    return decided, tasks


class Listening(Judge):
    def __init__(self, chat: Chat, timeline: Timeline) -> None:
        super().__init__(chat, timeline)
        self.asked: list[tuple[Found, Found, Relation]] = []

    def relation(self, earlier: Found, later: Found) -> Relation:
        answer = super().relation(earlier, later)
        self.asked.append((earlier, later, answer))
        return answer


def ident(meeting: str, earlier: Found, later: Found) -> str:
    """The same for both models when they wrote the same texts."""
    return hashlib.sha1(f"{meeting}|{earlier.text}|{later.text}".encode()).hexdigest()[:6]


def filed(folder: Path, meeting: str) -> dict[str, Pair]:
    file = _file(folder / "pairs", meeting)
    return json.loads(file.read_text("utf-8")) if file.exists() else {}


def _file(folder: Path, meeting: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{Path(meeting.replace(':', '-')).name}.json"


def _write(file: Path, content: object) -> None:
    file.write_text(json.dumps(content, ensure_ascii=False, indent=1), "utf-8")


def collect(name: str, folder: Path, meetings: Sequence[str]) -> None:
    with model(name, folder, live=True) as chat:
        for meeting in meetings:
            began, asked_before = chat.seconds, chat.asked
            timeline = Timeline(said := transcript(meeting))
            decided, tasks = read(chat, said)
            asking = Listening(chat, timeline)
            reading = chat.seconds - began
            decisions, left = settle(decided, tasks, asking, timeline)

            pairs = filed(folder, meeting)
            for earlier, later, _ in asking.asked:
                pairs.setdefault(
                    ident(meeting, earlier, later),
                    Pair(
                        by=name,
                        earlier=(earlier.text, list(earlier.evidence)),
                        later=(later.text, list(later.evidence)),
                    ),
                )
            _write(_file(folder / "pairs", meeting), pairs)
            settled = {
                "decisions": [asdict(each) for each in decisions],
                "tasks": [asdict(each) for each in left],
            }
            _write(_file(folder / name, meeting), settled)

            listed = sum(len(each.decisions) for each in decided) + len(tasks)
            answers = Counter(answer.name for *_, answer in asking.asked)
            print(
                f"{meeting}: {listed} found, {len(decisions)}+{len(left)} left, "
                f"{len(asking.asked)} pairs {dict(answers)}, {reading:.0f} s to read and "
                f"{chat.seconds - began - reading:.0f} s to settle, "
                f"{chat.asked - asked_before} new answers",
                flush=True,
            )


def show(folder: Path, meetings: Sequence[str]) -> None:
    for meeting in meetings:
        said = transcript(meeting)
        timeline = Timeline(said)
        print(f"\n===== {Path(meeting).name}")
        for key, pair in sorted(filed(folder, meeting).items()):
            print(f"\n## {key}")
            for title, item in (("前", _found(pair["earlier"])), ("後", _found(pair["later"]))):
                print(f"{title}：{item.text}")
                marked = {timeline.first((each,)) for each in item.evidence}
                near = {n + d for n in marked for d in (-1, 0, 1) if 0 <= n + d}
                for n in sorted(near):
                    if n < len(said.utterances):
                        line = timeline.names.said(said.utterances[n]).removeprefix("說話者 ")
                        print(f"   {'*' if n in marked else ' '}{n} {line[:150]}")


def _found(item: tuple[str, list[str]]) -> Found:
    text, evidence = item
    return Found(text, tuple(UtteranceId(each) for each in evidence))


def questions(folder: Path, labels: Mapping[str, str], meeting: str) -> Iterator[Question]:
    if meeting.startswith("invented:"):
        for case in cases():
            if case.tuned_on == (meeting == "invented:dev"):
                yield Question(case.label, case.earlier, case.later, Timeline(case.transcript))
        return
    timeline = Timeline(transcript(meeting))
    for key, pair in filed(folder, meeting).items():
        if key in labels:
            yield Question(labels[key], _found(pair["earlier"]), _found(pair["later"]), timeline)


def judge(
    name: str, folder: Path, labels: Mapping[str, str], meetings: Sequence[str], *, asking: bool
) -> None:
    table: Counter[tuple[str, str]] = Counter()
    with model(name, folder, live=asking) as chat:
        for each in (q for meeting in meetings for q in questions(folder, labels, meeting)):
            answer = _LABELS[Judge(chat, each.timeline).relation(each.earlier, each.later)]
            table[each.label, answer] += 1
            if not asking and each.label not in (answer, _BORDERLINE):
                print(f"  {each.label}, judged {answer}: {each.earlier.text} | {each.later.text}")
        print(f"\n{name}, {table.total()} pairs in {chat.seconds:.0f} s, label by answer")
    print("   ", *(f"{answer:>4}" for answer in _LABELS.values()))
    for label in (*_LABELS.values(), _BORDERLINE):
        print(f"   {label}", *(f"{table[label, answer]:>4}" for answer in _LABELS.values()))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    try:
        match sys.argv[1:]:
            case ["collect", name, folder, *meetings]:
                collect(name, Path(folder), meetings)
            case ["show", folder, *meetings]:
                show(Path(folder), meetings)
            case ["judge" | "wrong" as command, name, folder, file, *meetings]:
                rows = Path(file).read_text("utf-8").splitlines()
                labels = {key: label for key, label in map(str.split, filter(None, rows))}
                judge(name, Path(folder), labels, meetings, asking=command == "judge")
            case _:
                raise SystemExit(__doc__)
    except NotKept:
        print("out of time or never asked, run again")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
