"""Meetings of AISHELL-4 and AliMeeting as the transcripts the app would make of them.

`<id>` is a whole session as people wrote it down. `<id>@<engine>` is the stretch of about ten
minutes that `scripts/m0/asr` had recognised by that engine, with the speakers of the reference.
A folder with a `transcript.json` is a meeting of the app itself. The texts may not go into git.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from backend.core.merge import merge
from backend.core.model import (
    AsrSegment,
    Origin,
    Speaker,
    SpeakerId,
    SpeakerTurn,
    Track,
    Transcript,
    Utterance,
    UtteranceId,
)
from backend.core.zh_script import traditional

M0 = Path("D:/WebProject/meeting-minutes-ai/.work/m0")
_TIER = re.compile(r'class = "IntervalTier"\s+name = "([^"]*)"(.*?)(?=item \[\d+\]:|\Z)', re.S)
_INTERVAL = re.compile(r'xmin = ([\d.]+)\s+xmax = ([\d.]+)\s+text = "((?:[^"]|"")*)"')
_MARK = re.compile(r"<[^>]*>|\[[^\]]*\]|&")


def transcript(name: str, previous: Transcript | None = None) -> Transcript:
    """With `previous` the lines keep their ids where they can, as when the app runs again."""
    if (saved := Path(name) / "transcript.json").exists():
        return _saved(saved)
    session, _, engine = name.partition("@")
    segments, turns = _recognised(session, engine) if engine else _written_down(session)
    texts = traditional([segment.text for segment in segments])
    heard = [
        AsrSegment(segment.start_ms, segment.end_ms, text, segment.track)
        for segment, text in zip(segments, texts, strict=True)
    ]
    return merge(heard, turns, previous, new_turns=False)


def _written_down(session: str) -> tuple[list[AsrSegment], list[SpeakerTurn]]:
    (path,) = (M0 / "data").rglob(f"{session}.TextGrid")
    raw = path.read_bytes()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8")
    said = [
        (round(float(start) * 1000), round(float(end) * 1000), speaker, spoken)
        for speaker, body in _TIER.findall(text)
        for start, end, words in _INTERVAL.findall(body)
        if (spoken := _MARK.sub("", words).strip())
    ]
    said.sort()
    return (
        [AsrSegment(start, end, spoken, Track.MIX) for start, end, _, spoken in said],
        [SpeakerTurn(start, end, SpeakerId(speaker)) for start, end, speaker, _ in said],
    )


def _recognised(session: str, engine: str) -> tuple[list[AsrSegment], list[SpeakerTurn]]:
    window = json.loads((M0 / f"asr/inputs/{session}.json").read_text("utf-8"))
    run = json.loads((M0 / f"asr/runs/{window['corpus']}-{engine}.json").read_text("utf-8"))
    return (
        [
            AsrSegment(each["start_ms"], each["end_ms"], each["text"], Track.MIX)
            for each in run["heard"][f"{session}.far"]
        ],
        [
            SpeakerTurn(each["start_ms"], each["end_ms"], SpeakerId(each["speaker"]))
            for each in window["said"]
        ],
    )


def _saved(path: Path) -> Transcript:
    doc = json.loads(path.read_text("utf-8"))
    return Transcript(
        tuple(Speaker(SpeakerId(s["id"]), s["label"], s["name"]) for s in doc["speakers"]),
        tuple(
            Utterance(
                UtteranceId(u["id"]),
                u["start_ms"],
                u["end_ms"],
                SpeakerId(u["speaker_id"]) if u["speaker_id"] else None,
                u["text"],
                Track(u["track"]),
                Origin(u["origin"]),
            )
            for u in doc["utterances"]
        ),
    )
