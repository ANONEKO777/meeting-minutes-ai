"""Recognised text plus speaker turns make the transcript. Pure: nothing here reads a file.

What a rerun does with a person's work:

* An utterance a person changed, cut or joined (`origin` user) keeps its id, time, speaker and
  text, and owns its stretch of its track. Freshly recognised text that falls inside that stretch
  is dropped.
* A new utterance takes the id of the old one it repeats, or of the one that covered the same
  stretch, so decisions and action items still point at the right place.
* A fresh speaker takes the id and name of the old speaker who said the same stretches. When the
  turns are the ones the old transcript was made from, two fresh speakers may take one old speaker,
  which keeps speakers a person merged together. When the turns are new, each old speaker is taken
  once, because the person asked for the voices to be told apart again.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import groupby

from backend.core import clauses
from backend.core.model import (
    AsrSegment,
    Origin,
    Span,
    Speaker,
    SpeakerId,
    SpeakerTurn,
    Track,
    Transcript,
    Utterance,
    UtteranceId,
)
from backend.core.timeline import Timed, Timeline, overlap_ms

MIC_SPEAKER = SpeakerId("me")
MIC_LABEL = "我"

NEAR_MS = 500
"""How far outside every turn speech may be and still belong to the nearest one."""
INTERJECTION_SHARE = 0.8
JOIN_GAP_MS = 1000
SETTLED_MS = 5_000
"""An utterance this long ends at its next sentence end."""
LONGEST_MS = 30_000
SAME_STRETCH = 0.5


@dataclass(frozen=True, slots=True)
class _Piece:
    start_ms: int
    end_ms: int
    text: str
    track: Track
    speaker: SpeakerId | None


def speaker_at(when: Timed, turns: Timeline[SpeakerTurn]) -> SpeakerId | None:
    """The policy: who said what was heard at `when`. The voice heard longest during it, except
    that where voices overlap for about as long, the one with the shorter turn is speaking up
    inside the other's. Outside every turn it is the nearest voice within `NEAR_MS`."""
    heard: Counter[SpeakerId] = Counter()
    turn_ms: dict[SpeakerId, int] = {}
    for turn in turns.between(when.start_ms, when.end_ms):
        heard[turn.speaker_id] += overlap_ms(turn, when)
        length = turn.end_ms - turn.start_ms
        turn_ms[turn.speaker_id] = min(turn_ms.get(turn.speaker_id, length), length)
    if heard:
        enough = max(heard.values()) * INTERJECTION_SHARE
        rivals = [speaker for speaker, ms in heard.items() if ms >= enough]
        return min(rivals, key=lambda speaker: (turn_ms[speaker], -heard[speaker], speaker))
    near = turns.between(when.start_ms - NEAR_MS, when.end_ms + NEAR_MS)
    if not near:
        return None
    return min(
        near, key=lambda t: max(t.start_ms - when.end_ms, when.start_ms - t.end_ms)
    ).speaker_id


def _clauses(segment: AsrSegment) -> list[AsrSegment]:
    """The segment cut at its punctuation, each clause with its share of the time by length. An
    engine gives no time inside a segment, so this is as near as a change of speaker can be put."""
    texts = clauses.split(segment.text)
    total = sum(map(len, texts)) or 1
    length = segment.end_ms - segment.start_ms
    out: list[AsrSegment] = []
    said = 0
    for text in texts:
        start = segment.start_ms + length * said // total
        said += len(text)
        end = segment.start_ms + length * said // total
        out.append(replace(segment, start_ms=start, end_ms=end, text=text))
    return out


def _pieces(
    segments: Iterable[AsrSegment],
    turns: Timeline[SpeakerTurn],
    owned: Mapping[Track, Timeline[Utterance]],
) -> list[_Piece]:
    pieces: list[_Piece] = []
    for segment in segments:
        said: list[_Piece | None] = []
        for clause in _clauses(segment):
            inside = sum(
                overlap_ms(mine, clause)
                for mine in owned[segment.track].between(clause.start_ms, clause.end_ms)
            )
            if inside * 2 > clause.end_ms - clause.start_ms:
                said.append(None)
                continue
            mic = segment.track is Track.MIC
            speaker = MIC_SPEAKER if mic else speaker_at(clause, turns)
            said.append(_Piece(clause.start_ms, clause.end_ms, clause.text, segment.track, speaker))
        for _, run in groupby(said, key=lambda p: None if p is None else (p.speaker,)):
            same = [piece for piece in run if piece is not None]
            text = "".join(piece.text for piece in same).strip()
            if text:
                pieces.append(replace(same[0], end_ms=same[-1].end_ms, text=text))
    return pieces


def joined(before: str, after: str) -> str:
    """With a space where either side is Latin writing that needs one."""
    latin = after[:1].isascii() and before[-1:].isascii()
    return f"{before} {after}" if latin else before + after


def _utterances(pieces: Iterable[_Piece], owned: Timeline[Utterance]) -> list[Utterance]:
    """One track's pieces as utterances without ids. Pieces of one speaker are joined while
    nothing comes between them."""
    out: list[Utterance] = []
    for piece in sorted(pieces, key=lambda p: (p.start_ms, p.end_ms)):
        last = out[-1] if out else None
        if (
            last is not None
            and last.speaker_id == piece.speaker
            and piece.start_ms - last.end_ms <= JOIN_GAP_MS
            and piece.end_ms - last.start_ms <= LONGEST_MS
            and not (last.end_ms - last.start_ms >= SETTLED_MS and clauses.ends_sentence(last.text))
            and not owned.between(last.start_ms, piece.end_ms)
        ):
            text = joined(last.text, piece.text)
            out[-1] = replace(last, end_ms=max(last.end_ms, piece.end_ms), text=text)
            continue
        out.append(
            Utterance(
                UtteranceId(""),
                piece.start_ms,
                piece.end_ms,
                piece.speaker,
                piece.text,
                piece.track,
                Origin.MODEL,
            )
        )
    return out


def _with_ids(fresh: Sequence[Utterance], old: Sequence[Utterance]) -> list[Utterance]:
    taken = {u.id for u in old if u.origin is Origin.USER}
    before = {
        track: Timeline(u for u in old if u.track is track and u.origin is Origin.MODEL)
        for track in Track
    }
    matches: list[tuple[bool, int, int, UtteranceId]] = []
    for index, new in enumerate(fresh):
        for was in before[new.track].between(new.start_ms, new.end_ms):
            shared = overlap_ms(new, was)
            whole = max(new.end_ms, was.end_ms) - min(new.start_ms, was.start_ms)
            if was.text == new.text or shared >= whole * SAME_STRETCH:
                matches.append((was.text == new.text, shared, -index, was.id))
    ids: dict[int, UtteranceId] = {}
    for _, _, negative, id in sorted(matches, reverse=True):
        if -negative not in ids and id not in taken:
            ids[-negative] = id
            taken.add(id)
    taken |= {u.id for u in old}
    out: list[Utterance] = []
    for index, new in enumerate(fresh):
        id = ids.get(index)
        if id is None:
            seed = f"{new.track}|{new.start_ms}|{new.text}"
            while id is None or id in taken:
                id = UtteranceId(f"u{hashlib.sha256(seed.encode()).hexdigest()[:10]}")
                seed += "|"
            taken.add(id)
        out.append(replace(new, id=id))
    return out


def _settled_speakers(
    fresh: Sequence[Utterance], old: Transcript, *, new_turns: bool
) -> dict[SpeakerId, SpeakerId]:
    """The id in the transcript of each voice of `fresh`."""
    before = {track: Timeline(u for u in old.utterances if u.track is track) for track in Track}
    shared: Counter[tuple[SpeakerId, SpeakerId]] = Counter()
    for new in fresh:
        if new.speaker_id is None:
            continue
        for was in before[new.track].between(new.start_ms, new.end_ms):
            if was.speaker_id is not None:
                shared[new.speaker_id, was.speaker_id] += overlap_ms(new, was)
    settled: dict[SpeakerId, SpeakerId] = {}
    taken: set[SpeakerId] = set()
    for (voice, speaker), _ in sorted(shared.items(), key=lambda item: (-item[1], item[0])):
        if voice in settled or (new_turns and speaker in taken):
            continue
        settled[voice] = speaker
        taken.add(speaker)
    used = {speaker.id for speaker in old.speakers}
    number = 1
    for new in fresh:
        voice = new.speaker_id
        if voice is None or voice in settled:
            continue
        if voice == MIC_SPEAKER and MIC_SPEAKER not in used:
            settled[voice] = MIC_SPEAKER
        else:
            while (free := SpeakerId(f"s{number}")) in used:
                number += 1
            settled[voice] = free
        used.add(settled[voice])
    return settled


def _speaker(id: SpeakerId) -> Speaker:
    label = MIC_LABEL if id == MIC_SPEAKER else f"說話者 {id.removeprefix('s')}"
    return Speaker(id, label, None)


_NOTHING = Transcript((), ())


def merge(
    segments: Sequence[AsrSegment],
    turns: Sequence[SpeakerTurn],
    previous: Transcript | None = None,
    *,
    new_turns: bool = True,
) -> Transcript:
    """`turns` are about the track that is not the microphone, which is one person."""
    old = previous or _NOTHING
    mine = [u for u in old.utterances if u.origin is Origin.USER]
    owned = {track: Timeline(u for u in mine if u.track is track) for track in Track}
    by_track: defaultdict[Track, list[_Piece]] = defaultdict(list)
    for piece in _pieces(segments, Timeline(turns), owned):
        by_track[piece.track].append(piece)
    fresh = [u for track, said in by_track.items() for u in _utterances(said, owned[track])]
    fresh.sort(key=_order)
    settled = _settled_speakers(fresh, old, new_turns=new_turns)
    fresh = [
        replace(u, speaker_id=None if u.speaker_id is None else settled[u.speaker_id])
        for u in fresh
    ]
    utterances = sorted([*_with_ids(fresh, old.utterances), *mine], key=_order)
    speaking = {u.speaker_id for u in utterances}
    kept = [s for s in old.speakers if s.id in speaking or s.name is not None]
    known = {s.id for s in kept}
    first_heard = dict.fromkeys(u.speaker_id for u in utterances if u.speaker_id is not None)
    kept += [_speaker(id) for id in first_heard if id not in known]
    return Transcript(tuple(kept), tuple(utterances))


def _order(utterance: Utterance) -> tuple[int, int]:
    return utterance.start_ms, utterance.end_ms


def whole_track(spans: Sequence[Span], speaker: SpeakerId) -> list[SpeakerTurn]:
    """The turns of a track with one voice."""
    return [SpeakerTurn(span.start_ms, span.end_ms, speaker) for span in spans]
