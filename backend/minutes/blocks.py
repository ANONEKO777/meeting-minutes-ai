"""Cut a transcript into the parts one model request reads."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from backend.core.model import Speaker, SpeakerId, Transcript, Utterance

NOBODY = "不明"
_CHINESE_CHARS_PER_TOKEN = 1.3
_OTHER_CHARS_PER_TOKEN = 3.0
_TOKENS_PER_LINE = 6
"""For the number, the brackets, the colon and the end of the line."""


@dataclass(frozen=True, slots=True)
class Block:
    """Lines are numbered from 1 in the order the model sees them, `before` first. `before`
    repeats the end of the previous block, so that an agreement cut in two is still understood."""

    before: tuple[Utterance, ...]
    lines: tuple[Utterance, ...]

    @property
    def shown(self) -> tuple[Utterance, ...]:
        return self.before + self.lines

    @property
    def start_ms(self) -> int:
        return self.lines[0].start_ms

    @property
    def end_ms(self) -> int:
        return max(line.end_ms for line in self.lines)


class Names:
    """What each speaker is called in a prompt."""

    def __init__(self, speakers: Sequence[Speaker]) -> None:
        self._names = {speaker.id: speaker.name or speaker.label for speaker in speakers}

    def of(self, speaker_id: SpeakerId | None) -> str:
        return self._names.get(speaker_id, NOBODY) if speaker_id is not None else NOBODY

    def find(self, name: str) -> SpeakerId | None:
        """The one speaker `name` means. 雅婷 means 林雅婷 when only one name holds it."""
        exact = [who for who, known in self._names.items() if known == name]
        if exact:
            return exact[0] if len(exact) == 1 else None
        part = [
            who
            for who, known in self._names.items()
            if len(name) >= 2 and len(known) >= 2 and (name in known or known in name)
        ]
        return part[0] if len(part) == 1 else None

    def said(self, line: Utterance) -> str:
        return f"{self.of(line.speaker_id)}：{' '.join(line.text.split())}"


def estimate_tokens(text: str) -> int:
    chinese = sum("\u3000" <= char <= "\uffef" for char in text)
    return math.ceil(
        chinese / _CHINESE_CHARS_PER_TOKEN + (len(text) - chinese) / _OTHER_CHARS_PER_TOKEN
    )


def cut(transcript: Transcript, block_tokens: int, overlap_tokens: int) -> list[Block]:
    """Blocks of about the same size, none above `block_tokens` unless one utterance is. A rest
    shorter than the overlap goes with the block before it, because goodbyes alone have no topic."""
    names = Names(transcript.speakers)
    lines = [line for line in transcript.utterances if line.text.strip()]
    if not lines:
        return []
    sizes = [estimate_tokens(names.said(line)) + _TOKENS_PER_LINE for line in lines]
    room = block_tokens - overlap_tokens
    share = sum(sizes) / math.ceil(sum(sizes) / room)
    blocks: list[Block] = []
    start = 0
    while start < len(lines):
        stop, used = start, 0
        while stop < len(lines) and (
            stop == start or (used + sizes[stop] <= room and used + sizes[stop] / 2 <= share)
        ):
            used += sizes[stop]
            stop += 1
        if sum(sizes[stop:]) < overlap_tokens:
            stop = len(lines)
        first, carried = start, 0
        while first > 0 and carried + sizes[first - 1] <= overlap_tokens:
            first -= 1
            carried += sizes[first]
        blocks.append(Block(tuple(lines[first:start]), tuple(lines[start:stop])))
        start = stop
    return blocks
