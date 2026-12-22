"""Two ways to put speakers on recognised text, scored with cpCER.

python scripts/model_slot.py --need-gb 0.7 -- <python> merge.py recognise whisper CORPUS ID...
python merge.py score whisper CORPUS ID...

(a) `words`: recognise what the VAD found, then give each word a speaker by time.
(b) `turns`: cut at the diarizer's turns first, then recognise each cut.

cpCER: each speaker's words are joined in order of time. The reference and hypothesis speakers are
paired one to one so that the character edits are fewest, a speaker without a partner counts whole,
and the sum of the edits is divided by the reference characters. A right word on the wrong speaker
costs twice, as a deletion and as an insertion.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from asr import Word, packed, plain, recognise, speech, turn_cuts
from common import (
    WORK,
    Meeting,
    Turn,
    best_mapping,
    edit_distance,
    load_meetings,
    read_wav,
    score_der,
)
from report import nemotron

SETTINGS = {"threshold": 0.5, "min_on": 200, "min_off": 300, "min_total": 5000}
SOURCES = ("found", "true")


@dataclass(frozen=True, slots=True)
class Spoken(Word):
    speaker: str


@dataclass(frozen=True, slots=True)
class Line:
    """What the transcript shows as one utterance."""

    words: tuple[Spoken, ...]

    @property
    def text(self) -> str:
        return "".join(w.text for w in self.words)


def turns_of(meeting: Meeting, source: str) -> list[Turn]:
    return meeting.turns if source == "true" else nemotron(meeting, None, SETTINGS)


def words_path(engine: str, meeting: Meeting, cut: str) -> Path:
    return WORK / "diar" / "words" / engine / meeting.corpus / f"{meeting.id}.{cut}.json"


def recognise_next(engine: str, meetings: Sequence[Meeting]) -> int:
    """One missing recognition, so the model slot is held for minutes only. 3 when it did one."""
    for meeting in meetings:
        audio = read_wav(meeting.wav)
        for cut in ("vad", *(f"turns-{s}" for s in SOURCES)):
            target = words_path(engine, meeting, cut)
            if target.exists():
                continue
            if cut == "vad":
                cuts = [(a, b, "") for a, b in packed(speech(audio))]
            else:
                cuts = turn_cuts(turns_of(meeting, cut.removeprefix("turns-")))
            started = time.perf_counter()
            words = recognise(engine, audio, [(a, b) for a, b, _ in cuts])
            seconds = time.perf_counter() - started
            spoken = [Spoken(w.start, w.end, w.text, w.piece, cuts[w.piece][2]) for w in words]
            target.parent.mkdir(parents=True, exist_ok=True)
            sent = sum(b - a for a, b, _ in cuts)
            result = {
                "seconds": seconds,
                "cuts": len(cuts),
                "sent_ms": sent,
                "words": [asdict(word) for word in spoken],
            }
            target.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            print(
                f"{meeting.id} {cut}: {len(cuts)} cuts, {sent / 1000:.0f} s sent, {seconds:.0f} s",
                flush=True,
            )
            return 3
    return 0


def load_words(engine: str, meeting: Meeting, cut: str) -> list[Spoken]:
    raw = json.loads(words_path(engine, meeting, cut).read_text(encoding="utf-8"))
    return [Spoken(**word) for word in raw["words"]]


def attributed(words: Sequence[Spoken], turns: Sequence[Turn]) -> list[Spoken]:
    """Each word goes to the speaker who talks during most of it, else to the nearest turn.

    Where several talk through the whole word, the speaker of the word before keeps it.
    """
    result: list[Spoken] = []
    ordered = sorted(turns, key=lambda t: t.start)
    longest = max((t.end - t.start for t in turns), default=0)
    first = 0
    for word in sorted(words, key=lambda w: w.start):
        while first < len(ordered) and ordered[first].start < word.start - longest - 5000:
            first += 1
        shared: dict[str, int] = defaultdict(int)
        distance: dict[str, int] = {}
        for turn in ordered[first:]:
            if turn.start > word.end + 5000:
                break
            shared[turn.speaker] += max(0, min(word.end, turn.end) - max(word.start, turn.start))
            gap = max(turn.start - word.end, word.start - turn.end, 0)
            distance[turn.speaker] = min(gap, distance.get(turn.speaker, gap))
        before = result[-1].speaker if result else ""
        if not distance:
            speaker = before
        elif max(shared.values()) > 0:
            speaker = max(shared, key=lambda s: (shared[s], s == before))
        else:
            speaker = min(distance, key=lambda s: (distance[s], s != before))
        result.append(Spoken(word.start, word.end, word.text, word.piece, speaker))
    return result


def lines_of(words: Sequence[Spoken], pause: int = 1000) -> list[Line]:
    groups: list[list[Spoken]] = []
    for word in words:
        last = groups[-1][-1] if groups else None
        if last and last.speaker == word.speaker and word.start - last.end < pause:
            groups[-1].append(word)
        else:
            groups.append([word])
    return [Line(tuple(group)) for group in groups]


def phrases(words: Sequence[Spoken], pause: int = 300) -> list[list[Spoken]]:
    groups: list[list[Spoken]] = []
    for word in words:
        last = groups[-1][-1] if groups else None
        ended = last is not None and last.text[-1] in "。？！，,.?!、；"
        if last and not ended and last.piece == word.piece and word.start - last.end < pause:
            groups[-1].append(word)
        else:
            groups.append([word])
    return groups


def relabelled(group: Sequence[Spoken], speaker: str) -> list[Spoken]:
    return [Spoken(w.start, w.end, w.text, w.piece, speaker) for w in group]


def by_phrase(words: Sequence[Spoken]) -> list[Spoken]:
    """No split inside a phrase: all of it goes to the speaker of most of its characters."""
    result: list[Spoken] = []
    for group in phrases(words):
        votes: Counter[str] = Counter()
        for word in group:
            votes[word.speaker] += len(word.text)
        result += relabelled(group, votes.most_common(1)[0][0])
    return result


def smoothed(words: Sequence[Spoken], shortest: int = 400) -> list[Spoken]:
    """A stretch under `shortest` between two stretches of one other speaker joins them."""
    lines = [list(line.words) for line in lines_of(words, pause=10**9)]
    for i in range(1, len(lines) - 1):
        before, here, after = lines[i - 1], lines[i], lines[i + 1]
        same = before[0].speaker == after[0].speaker
        if same and here[-1].end - here[0].start < shortest:
            lines[i] = relabelled(here, before[0].speaker)
    return [word for line in lines for word in line]


def texts(meeting: Meeting) -> dict[str, str]:
    said: dict[str, str] = defaultdict(str)
    for item in sorted(meeting.said, key=lambda s: s.start):
        said[item.speaker] += plain(item.text)
    return dict(said)


def cp_edits(refs: dict[str, str], hyps: dict[str, str]) -> int:
    gain = {
        (r, h): float(len(a) + len(b) - edit_distance(a, b))
        for r, a in refs.items()
        for h, b in hyps.items()
    }
    pairs = best_mapping(gain, list(refs), list(hyps))
    unpaired = sum(map(len, refs.values())) + sum(map(len, hyps.values()))
    return unpaired - round(sum(gain[r, h] for h, r in pairs.items()))


def corrections(
    meeting: Meeting, words: Sequence[Spoken], speakers: dict[str, str]
) -> Counter[str]:
    """What a person has to do after naming the speakers.

    `reassign`: most of a line belongs to somebody else. `split`: a line is mostly right but holds
    a run of four or more characters of somebody else. A word is right when its speaker talks in
    the reference within 250 ms of its middle, or when nobody does.
    """
    turns = sorted(meeting.turns, key=lambda t: t.start)

    def right(word: Spoken) -> bool:
        middle = (word.start + word.end) // 2
        near = {t.speaker for t in turns if t.start - 250 <= middle <= t.end + 250}
        return not near or speakers.get(word.speaker) in near

    todo: Counter[str] = Counter()
    for line in lines_of(words):
        marks = [(right(word), len(plain(word.text))) for word in line.words]
        size = sum(n for _, n in marks)
        if not size:
            continue
        todo["lines"] += 1
        wrong = sum(n for ok, n in marks if not ok)
        run = longest = 0
        for ok, n in marks:
            run = 0 if ok else run + n
            longest = max(longest, run)
        todo["reassign"] += wrong * 2 > size
        todo["split"] += wrong * 2 <= size and longest >= 4
        todo["wrong_chars"] += wrong
        todo["chars"] += size
    return todo


def score(engine: str, meetings: Sequence[Meeting]) -> None:
    edits: Counter[str] = Counter()
    todo: dict[str, Counter[str]] = defaultdict(Counter)
    length = 0
    hours = sum(m.duration for m in meetings) / 3_600_000
    for meeting in meetings:
        refs = texts(meeting)
        size = sum(map(len, refs.values()))
        length += size
        row: dict[str, int] = {}
        for source in SOURCES:
            turns = turns_of(meeting, source)
            _, mapping = score_der(meeting.turns, turns, meeting.duration, collar=0, overlap=True)
            split = attributed(load_words(engine, meeting, "vad"), turns)
            ways = {
                "a phrase": by_phrase(split),
                "a word": split,
                "a word, smoothed": smoothed(split),
                "b turns": sorted(
                    load_words(engine, meeting, f"turns-{source}"), key=lambda w: w.start
                ),
            }
            for way, words in ways.items():
                hyps: dict[str, str] = defaultdict(str)
                for word in words:
                    hyps[word.speaker] += plain(word.text)
                name = f"{way} | {source} speakers"
                row[name] = cp_edits(refs, {k: v for k, v in hyps.items() if v})
                todo[name] += corrections(meeting, words, mapping)
        edits.update(row)
        print(
            meeting.id,
            len(meeting.speakers),
            size,
            {k: round(100 * v / size, 1) for k, v in row.items()},
            flush=True,
        )
    print(f"\npooled over {len(meetings)} meetings, {length} characters, {hours:.2f} h")
    for name, count in edits.items():
        t = todo[name]
        print(
            f"{name:36} cpCER {100 * count / length:5.1f}% | "
            f"per hour: lines {t['lines'] / hours:5.0f}, "
            f"reassign {t['reassign'] / hours:5.1f}, split {t['split'] / hours:5.1f} | "
            f"characters on the wrong speaker {100 * t['wrong_chars'] / t['chars']:4.1f}%"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("recognise", "score"))
    parser.add_argument("engine", choices=("whisper", "qwen"))
    parser.add_argument("corpus")
    parser.add_argument("ids", nargs="+")
    options = parser.parse_args()
    meetings = [m for m in load_meetings(options.corpus) if m.id in options.ids]
    if options.step == "recognise":
        return recognise_next(options.engine, meetings)
    score(options.engine, meetings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
