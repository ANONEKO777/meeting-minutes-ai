from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from backend.live.audio import SAMPLE_RATE, Samples
from backend.live.segmenter import FRAME_MS, FRAME_SAMPLES, Rules, Segmenter, Stretch
from tests.live.sounds import loudness, silence, speech

NEAR = 2 * FRAME_MS


def cut(*sounds: Samples, step: int = 800, start_ms: int = 0) -> list[Stretch]:
    """Everything the segmenter says when the sounds arrive `step` samples at a time."""
    segmenter = Segmenter(loudness, start_ms=start_ms)
    whole = np.concatenate(sounds)
    said = [
        stretch
        for begin in range(0, len(whole), step)
        for stretch in segmenter.feed(whole[begin : begin + step])
    ]
    return said + segmenter.flush()


def finals(stretches: list[Stretch]) -> list[Stretch]:
    return [stretch for stretch in stretches if stretch.final]


def test_silence_gives_nothing() -> None:
    assert cut(silence(60_000)) == []


def test_two_sentences_keep_their_times_from_the_start_of_the_file() -> None:
    first, second = finals(cut(silence(1000), speech(1500), silence(1000), speech(2000)))
    pad = Rules().pad_ms
    assert first.start_ms == pytest.approx(1000 - pad, abs=NEAR)
    assert first.end_ms == pytest.approx(2500 + pad, abs=NEAR)
    assert second.start_ms == pytest.approx(3500 - pad, abs=NEAR)
    assert second.end_ms == pytest.approx(5500, abs=NEAR)


def test_reading_from_the_middle_of_a_file_counts_from_its_start() -> None:
    from_zero = finals(cut(silence(1000), speech(1500)))[0]
    later = finals(cut(silence(1000), speech(1500), start_ms=600_000))[0]
    assert later.start_ms == from_zero.start_ms + 600_000


def test_a_sentence_is_final_as_soon_as_its_pause_is_long_enough() -> None:
    segmenter = Segmenter(loudness)
    segmenter.feed(speech(1500))
    assert finals(segmenter.feed(silence(Rules().pause_ms - 2 * FRAME_MS))) == []
    assert len(finals(segmenter.feed(silence(3 * FRAME_MS)))) == 1


def test_the_soft_start_of_a_sentence_right_after_a_pause_is_kept() -> None:
    pause = Rules().pause_ms + FRAME_MS
    first, second = finals(cut(speech(1000), silence(pause), speech(1000), silence(1000)))
    onset = 1000 + pause
    assert second.start_ms == pytest.approx(onset - Rules().pad_ms, abs=NEAR)
    assert first.end_ms <= second.start_ms


def test_a_short_pause_inside_a_sentence_does_not_cut_it() -> None:
    assert len(finals(cut(speech(1000), silence(300), speech(1000)))) == 1


def test_a_cough_is_dropped() -> None:
    assert cut(silence(1000), speech(120), silence(2000)) == []


def test_partials_of_long_speech_grow_and_share_the_start_of_their_final() -> None:
    *partials, final = cut(silence(500), speech(5200), silence(1000))
    assert final.final and not any(partial.final for partial in partials)
    assert len(partials) == 5
    assert {partial.start_ms for partial in partials} == {final.start_ms}
    ends = [partial.end_ms for partial in partials]
    assert ends == sorted(set(ends))


def test_speech_without_a_pause_is_cut_and_loses_no_sample() -> None:
    sound = speech(50_000)
    sound[:] = 8000 + np.arange(len(sound)) % 1000
    pieces = finals(cut(sound))
    assert len(pieces) > 3
    assert max(piece.end_ms - piece.start_ms for piece in pieces) <= Rules().max_ms
    joined = np.concatenate([piece.samples for piece in pieces])
    assert np.array_equal(joined[: len(sound)], sound)
    for before, after in zip(pieces, pieces[1:], strict=False):
        assert before.end_ms == after.start_ms


def test_the_forced_cut_is_where_the_voice_is_quietest() -> None:
    quiet = speech(200, level=1500)
    first, *_ = finals(cut(speech(13_000), quiet, speech(5000)))
    assert 13_000 - NEAR <= first.end_ms <= 13_200 + NEAR


def test_the_short_rest_of_a_word_after_a_forced_cut_is_kept() -> None:
    rules = Rules(max_ms=3200, cut_search_ms=96)
    segmenter = Segmenter(loudness, rules)
    said = segmenter.feed(np.concatenate([speech(3300), silence(2000)])) + segmenter.flush()
    assert sum(len(s.samples) for s in finals(said)) >= 3300 * SAMPLE_RATE // 1000


def test_a_long_stretch_ends_at_a_shorter_pause() -> None:
    first, second = finals(cut(speech(9000), silence(300), speech(2000), silence(1000)))
    assert first.end_ms < second.start_ms + NEAR
    assert first.end_ms == pytest.approx(9000 + Rules().pad_ms, abs=NEAR)


@pytest.mark.parametrize("step", [1, 511, FRAME_SAMPLES, 7000, 200_000])
def test_how_the_samples_arrive_does_not_change_the_finals(step: int) -> None:
    sounds = (silence(300), speech(700), silence(900), speech(1100), silence(700))
    if step == 1:
        sounds = tuple(sound[: len(sound) // 4] for sound in sounds)
    times = [(s.start_ms, s.end_ms) for s in finals(cut(*sounds, step=step))]
    assert times == [(s.start_ms, s.end_ms) for s in finals(cut(*sounds))]


def test_each_frame_is_scored_with_what_the_computer_played_at_that_moment() -> None:
    heard: list[tuple[float, float]] = []

    def score(frame: NDArray[np.float32], played: NDArray[np.float32]) -> float:
        heard.append((float(frame[0]), float(played[0])))
        return 0.0

    segmenter = Segmenter(score)
    mic, played = np.arange(2048, dtype=np.int16), np.arange(2048, dtype=np.int16) * 2
    for begin in range(0, 2048, 700):
        segmenter.feed(mic[begin : begin + 700], played[begin : begin + 700])
    segmenter.flush()

    assert [round(a * 32768) for a, _ in heard] == [0, 512, 1024, 1536]
    assert all(b == 2 * a for a, b in heard)
