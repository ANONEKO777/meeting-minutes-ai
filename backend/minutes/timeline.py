from __future__ import annotations

from collections.abc import Iterable, Sequence

from backend.core.model import Transcript, UtteranceId
from backend.minutes.blocks import Names

_QUOTE_CHARS = 400


class Timeline:
    """Where each utterance is in the meeting, and what it says."""

    def __init__(self, transcript: Transcript) -> None:
        self._names = Names(transcript.speakers)
        self._lines = {line.id: line for line in transcript.utterances}
        self._place = {line.id: at for at, line in enumerate(transcript.utterances)}

    def first(self, evidence: Sequence[UtteranceId]) -> int:
        return min(self._places(evidence), default=len(self._place))

    def last(self, evidence: Sequence[UtteranceId]) -> int:
        return max(self._places(evidence), default=len(self._place))

    def start_ms(self, evidence: Sequence[UtteranceId]) -> int:
        return min(self._lines[each].start_ms for each in evidence)

    def end_ms(self, evidence: Sequence[UtteranceId]) -> int:
        return max(self._lines[each].end_ms for each in evidence)

    def ordered(self, evidence: Iterable[UtteranceId]) -> tuple[UtteranceId, ...]:
        return tuple(sorted(set(evidence), key=self._place.__getitem__))

    def quote(self, evidence: Sequence[UtteranceId]) -> str:
        said = "\n".join(self._names.said(self._lines[e]) for e in evidence if e in self._lines)
        return said[:_QUOTE_CHARS]

    def _places(self, evidence: Sequence[UtteranceId]) -> list[int]:
        """What a person wrote may point at utterances that a new recognition has replaced."""
        return [self._place[each] for each in evidence if each in self._place]
