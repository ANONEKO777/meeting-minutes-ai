"""Who spoke for how long, worked out from the transcript."""

from __future__ import annotations

from dataclasses import dataclass

from backend.core.model import SpeakerId, Transcript


@dataclass(frozen=True, slots=True)
class SpeakingTime:
    speaker_id: SpeakerId | None
    total_ms: int
    share: float
    """Of all speaking time, from 0 to 1. People may talk at once, so it is not a share of the
    meeting."""


def speaking_time(transcript: Transcript) -> tuple[SpeakingTime, ...]:
    """Longest first. Time that one speaker's utterances share is counted once."""
    totals: dict[SpeakerId | None, int] = {}
    reached: dict[SpeakerId | None, int] = {}
    for said in sorted(transcript.utterances, key=lambda u: u.start_ms):
        start = max(said.start_ms, reached.get(said.speaker_id, 0))
        added = max(0, said.end_ms - start)
        totals[said.speaker_id] = totals.get(said.speaker_id, 0) + added
        reached[said.speaker_id] = max(reached.get(said.speaker_id, 0), said.end_ms)
    everybody = sum(totals.values()) or 1
    return tuple(
        SpeakingTime(speaker, ms, ms / everybody)
        for speaker, ms in sorted(totals.items(), key=lambda item: -item[1])
    )
