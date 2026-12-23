"""Do deleted items stay deleted when a real model writes the minutes again?

    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.rerun \
        ask <9b|27b> <folder> <meeting>...
    python -m scripts.m0.minutes.rerun show <9b|27b> <folder> <meeting>...

Every second decision, task, question and proposal is deleted as the page does it, and the
minutes are written again: from the same transcript, with another seed, and, for `<id>@qwen`,
from what Whisper heard in the same audio. `show` prints what may be a deleted item that came
back, and what was held back, for a person to judge.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from backend.core.model import ActionItem, Minutes, Note, Removed, Transcript
from backend.llm.client import Chat
from backend.minutes.wording import likeness
from backend.minutes.writer import Limits, write_minutes
from scripts.m0.minutes import real
from scripts.m0.minutes.pairs import transcript
from scripts.m0.minutes.replay import NotKept, model

SEED = 5
Items = Sequence[Note | ActionItem]


def write(chat: Chat, said: Transcript, keep: Minutes | None) -> Minutes:
    return write_minutes(
        said,
        chat,
        keep=keep,
        progress=lambda fraction: None,
        cancel=threading.Event(),
        limits=Limits(),
    )


def with_deleted(minutes: Minutes) -> Minutes:
    return replace(
        minutes,
        decisions=minutes.decisions[1::2],
        action_items=minutes.action_items[1::2],
        open_questions=minutes.open_questions[1::2],
        proposals=minutes.proposals[1::2],
        removed=Removed(
            decisions=minutes.decisions[::2],
            action_items=minutes.action_items[::2],
            open_questions=minutes.open_questions[::2],
            proposals=minutes.proposals[::2],
        ),
    )


def lists(minutes: Minutes | Removed) -> dict[str, Items]:
    return {
        "決議": minutes.decisions,
        "待辦": minutes.action_items,
        "未決": minutes.open_questions,
        "提議": minutes.proposals,
    }


def shown(item: Note | ActionItem) -> str:
    details = (
        f"｜{item.owner or item.owner_text}｜{item.due}" if isinstance(item, ActionItem) else ""
    )
    return f"{item.text}{details}"


def report(name: str, said: Transcript, removed: Removed, free: Minutes, after: Minutes) -> None:
    place = {line.id: n for n, line in enumerate(said.utterances)}
    old = [(kind, item) for kind, items in lists(removed).items() for item in items]
    left = {(kind, item.text) for kind, items in lists(after).items() for item in items}
    print(f"\n== {name}: {len(old)} deleted, {len(left)} in the new minutes")
    for kind, items in lists(free).items():
        for item in items:
            lines = {place[each] for each in item.evidence if each in place}
            near = [
                (likeness(item.text, each.text), was, each)
                for was, each in old
                if likeness(item.text, each.text) > 0.3
                or lines & {place[line] for line in each.evidence if line in place}
            ]
            back = (kind, item.text) in left
            if back and not near:
                continue
            print(f"{'BACK?' if back else 'held '} {kind} {shown(item)}")
            for value, was, each in sorted(near, key=lambda row: -row[0])[:3]:
                print(f"         {value:.2f} {was} {shown(each)}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    command, name, folder, *meetings = sys.argv[1:]
    asking = command == "ask"
    with model(name, Path(folder), live=asking) as chat:
        varied = chat.sampled(SEED)
        for meeting in meetings:
            said = transcript(meeting)
            ways = [("same", chat, said), ("seed", varied, said)]
            if meeting.endswith("@qwen"):
                other = real.transcript(meeting.replace("@qwen", "@whisper"), said)
                ways.append(("whisper", chat, other))
            try:
                keep = with_deleted(write(chat, said, None))
                for way, asked, lines in ways:
                    free = write(asked, lines, replace(keep, removed=Removed()))
                    after = write(asked, lines, keep)
                    if not asking:
                        report(f"{name} {meeting} {way}", lines, keep.removed, free, after)
                print(f"{meeting} done", flush=True)
            except NotKept:
                print(f"out of time in {meeting}, run again")
                return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
