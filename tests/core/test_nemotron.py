from __future__ import annotations

import numpy as np
import pytest

from backend.engines.nemotron import Floats, turns_from


def heard(*voices: list[tuple[float, float]]) -> Floats:
    """A minute in which each voice speaks from second to second, the first voices surest."""
    probs = np.full((6000, 8), 0.01, dtype=np.float32)
    for slot, stretches in enumerate(voices):
        for begin, end in stretches:
            probs[round(begin * 100) : round(end * 100), slot] = 0.9 - slot / 10
    return probs


def spoken(probs: Floats, people: int | None) -> list[tuple[int, int, str]]:
    return [(t.start_ms, t.end_ms, t.speaker_id) for t in turns_from(probs, people)]


def test_voices_may_speak_at_the_same_time() -> None:
    assert spoken(heard([(0, 10)], [(9, 20)]), None) == [
        (0, 10_000, "voice0"),
        (9000, 20_000, "voice1"),
    ]


def test_a_voice_heard_for_a_moment_is_not_one_more_person() -> None:
    probs = heard([(0, 10)], [(10, 11)], [(20, 30)])
    assert {who for *_, who in spoken(probs, None)} == {"voice0", "voice2"}
    assert sum(end - begin for begin, end, _ in spoken(probs, None)) == 21_000


def test_the_number_of_people_that_was_named_is_the_most_there_can_be() -> None:
    probs = heard([(0, 10)], [(10, 18)], [(20, 26)])
    assert {who for *_, who in spoken(probs, 2)} == {"voice0", "voice1"}
    assert sum(end - begin for begin, end, _ in spoken(probs, 2)) == 24_000


@pytest.mark.parametrize("people", [None, 3])
def test_a_short_recording_still_has_a_voice(people: int | None) -> None:
    assert spoken(heard([(1, 3)]), people) == [(1000, 3000, "voice0")]


def test_silence_has_no_turns() -> None:
    assert spoken(heard(), None) == []
