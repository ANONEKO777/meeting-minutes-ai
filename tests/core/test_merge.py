from __future__ import annotations

from dataclasses import replace

from backend.core.merge import merge
from backend.core.model import AsrSegment, Origin, SpeakerId, SpeakerTurn, Track, Transcript
from backend.core.statistics import speaking_time


def heard(start: int, end: int, text: str, track: Track = Track.MIX) -> AsrSegment:
    return AsrSegment(start, end, text, track)


def turn(start: int, end: int, who: str) -> SpeakerTurn:
    return SpeakerTurn(start, end, SpeakerId(who))


def said(transcript: Transcript) -> list[tuple[str | None, str]]:
    return [(u.speaker_id, u.text) for u in transcript.utterances]


def test_a_segment_across_two_speakers_is_cut_at_the_clause_nearest_the_change() -> None:
    segment = heard(0, 6000, "文件先補齊，下週三交。好，那我來寫文件。")
    made = merge([segment], [turn(0, 3300, "A"), turn(3300, 6000, "B")])
    assert said(made) == [("s1", "文件先補齊，下週三交。"), ("s2", "好，那我來寫文件。")]
    first, second = made.utterances
    assert first.start_ms == 0
    assert first.end_ms == second.start_ms
    assert second.end_ms == 6000


def test_a_segment_without_punctuation_goes_to_whoever_spoke_most_of_it() -> None:
    made = merge([heard(0, 3000, "沒有標點的一句話")], [turn(0, 1000, "A"), turn(1000, 3000, "B")])
    assert said(made) == [("s1", "沒有標點的一句話")]
    assert len(made.speakers) == 1


def test_a_short_answer_inside_a_long_turn_belongs_to_the_one_who_answers() -> None:
    turns = [turn(0, 10_000, "A"), turn(4000, 4500, "B")]
    segments = [
        heard(0, 3900, "我說明一下，"),
        heard(4050, 4500, "對。"),
        heard(4600, 9000, "然後。"),
    ]
    assert said(merge(segments, turns)) == [
        ("s1", "我說明一下，"),
        ("s2", "對。"),
        ("s1", "然後。"),
    ]


def test_speech_outside_every_turn() -> None:
    turns = [turn(0, 1000, "A"), turn(9000, 10_000, "B")]
    made = merge([heard(1200, 2000, "近的。"), heard(4000, 5000, "遠的。")], turns)
    assert said(made) == [("s1", "近的。"), (None, "遠的。")]


def test_one_speaker_goes_on_in_one_utterance_until_a_pause() -> None:
    segments = [
        heard(0, 1000, "先用"),
        heard(1100, 2000, "Docker"),
        heard(2100, 3000, "test 一下。"),
    ]
    segments.append(heard(5000, 6000, "再來。"))
    made = merge(segments, [turn(0, 6000, "A")])
    assert said(made) == [("s1", "先用Docker test 一下。"), ("s1", "再來。")]


def test_a_long_speech_is_cut_at_a_sentence_end() -> None:
    segments = [heard(i * 3000, i * 3000 + 2900, f"第{i}句。") for i in range(8)]
    made = merge(segments, [turn(0, 24_000, "A")])
    assert len(made.utterances) == 2
    assert all(u.text.endswith("。") for u in made.utterances)


def test_both_tracks_at_once_keep_their_own_speaker() -> None:
    segments = [
        heard(0, 3000, "我先說。", Track.MIC),
        heard(1000, 2000, "嗯嗯。", Track.SYSTEM),
        heard(3000, 5000, "換我。", Track.SYSTEM),
    ]
    made = merge(segments, [turn(900, 2100, "A"), turn(3000, 5000, "B")])
    assert said(made) == [("me", "我先說。"), ("s1", "嗯嗯。"), ("s2", "換我。")]
    assert [s.label for s in made.speakers] == ["我", "說話者 1", "說話者 2"]


def test_ids_stay_with_the_text_when_something_is_inserted_before_it() -> None:
    turns = [turn(0, 10_000, "A")]
    old = merge([heard(2000, 2400, "好。"), heard(6000, 6400, "好。")], turns)
    new = merge(
        [heard(0, 400, "好。"), heard(2050, 2400, "好。"), heard(6000, 6500, "好。")], turns, old
    )
    assert [u.id for u in new.utterances[1:]] == [u.id for u in old.utterances]
    assert len({u.id for u in new.utterances}) == 3


def test_merging_again_gives_the_same_transcript() -> None:
    segments = [heard(0, 1900, "一。"), heard(2100, 4000, "二。"), heard(2100, 4000, "二。")]
    turns = [turn(0, 2000, "A"), turn(2000, 4000, "B")]
    once = merge(segments, turns)
    assert merge(segments, turns, once) == once
    assert merge(segments, turns, once, new_turns=False) == once


def test_an_edited_line_in_the_middle_of_a_long_segment_is_not_said_twice() -> None:
    turns = [turn(0, 9000, "A")]
    old = merge(
        [heard(0, 2400, "前面。"), heard(3500, 5900, "中間。"), heard(7500, 9000, "後面。")],
        turns,
    )
    middle = replace(old.utterances[1], text="改過。", origin=Origin.USER)
    edited = replace(old, utterances=(old.utterances[0], middle, old.utterances[2]))
    whole = heard(0, 9000, "這是前面的話啊，中間就這樣，後面還有一些話。")
    texts = [u.text for u in merge([whole], turns, edited).utterances]
    assert texts == ["這是前面的話啊，", "改過。", "後面還有一些話。"]


def test_speaking_time_counts_shared_time_of_one_speaker_once() -> None:
    old = merge(
        [heard(0, 3000, "一。"), heard(6000, 7000, "二。")],
        [turn(0, 3000, "A"), turn(6000, 7000, "B")],
    )
    again = replace(old.utterances[0], start_ms=2000, end_ms=3000)
    times = speaking_time(replace(old, utterances=(*old.utterances, again)))
    assert [(t.speaker_id, t.total_ms, t.share) for t in times] == [
        ("s1", 3000, 0.75),
        ("s2", 1000, 0.25),
    ]
    assert speaking_time(Transcript((), ())) == ()
