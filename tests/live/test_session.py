from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from backend.core.errors import AppError
from backend.core.model import LiveCaption, MeetingId, Track
from backend.live.session import LiveSession
from tests.live.fakes import FakeEngine, append, broken_load, ears, wait_for
from tests.live.sounds import silence, speech, voice


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def session(tmp_path: Path, engine: FakeEngine) -> Iterator[LiveSession]:
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine))
    session.begin()
    session.wait_until_loaded()
    yield session
    engine.gate.set()
    session.stop()


def captions(session: LiveSession) -> list[LiveCaption]:
    return [caption for _, caption in session.after(0)]


def finals(session: LiveSession) -> list[LiveCaption]:
    return [caption for caption in captions(session) if caption.final]


def test_a_sentence_is_captioned_while_the_recording_goes_on(
    tmp_path: Path, session: LiveSession
) -> None:
    append(tmp_path / "mic.pcm", speech(1500, 8000))
    append(tmp_path / "mic.pcm", silence(1000))
    wait_for(lambda: bool(finals(session)))
    (caption,) = finals(session)
    assert (caption.track, caption.start_ms, caption.text) == (Track.MIC, 0, "會議")


def test_a_name_on_the_list_is_captioned_the_way_the_person_writes_it(
    tmp_path: Path, engine: FakeEngine
) -> None:
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine, ("林昇",)))
    session.begin()
    append(tmp_path / "mic.pcm", speech(1500, 14000))
    append(tmp_path / "mic.pcm", silence(1000))
    wait_for(lambda: bool(finals(session)))
    session.stop()
    assert finals(session)[0].text == "請林昇說明"


def test_the_list_read_back_at_a_sound_without_speech_is_no_caption(
    tmp_path: Path, engine: FakeEngine
) -> None:
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine, ("雲杉", "林昇", "研華")))
    session.begin()
    append(tmp_path / "mic.pcm", speech(1500, 18000))
    append(tmp_path / "mic.pcm", silence(1000))
    append(tmp_path / "mic.pcm", speech(1500, 8000))
    append(tmp_path / "mic.pcm", silence(1000))
    wait_for(lambda: bool(finals(session)))
    session.stop()
    assert [caption.text for caption in captions(session)] == ["會議"]


def test_both_tracks_are_captioned_with_their_own_name(
    tmp_path: Path, session: LiveSession
) -> None:
    append(tmp_path / "mic.pcm", voice(1500, 6000, who=1))
    append(tmp_path / "system.pcm", voice(1500, 10000, who=2))
    session.stop()
    assert {(c.track, c.text) for c in finals(session)} == {
        (Track.MIC, "說話"),
        (Track.SYSTEM, "軟件"),
    }
    assert len({c.id for c in finals(session)}) == 2


def test_what_the_microphone_hears_of_the_loudspeaker_is_not_captioned_as_the_user(
    tmp_path: Path, session: LiveSession
) -> None:
    others = np.concatenate([voice(20_000, 10_000, who=2), silence(1000)])
    late = np.concatenate([silence(100), others[:-1600]])
    user = np.concatenate([silence(12_000), voice(2000, 6000, who=1), silence(7000)])
    append(tmp_path / "system.pcm", others)
    append(tmp_path / "mic.pcm", late // 2 + user)
    session.stop()
    mine = [c for c in finals(session) if c.track is Track.MIC and c.start_ms > 2000]
    assert [c.text for c in mine] == ["說話"]
    assert mine[0].start_ms == pytest.approx(12_000, abs=400)
    assert mine[0].end_ms == pytest.approx(14_000, abs=400)


def test_stop_captions_a_sentence_that_has_no_pause_after_it_and_ends_the_engine(
    tmp_path: Path, session: LiveSession, engine: FakeEngine
) -> None:
    append(tmp_path / "mic.pcm", speech(1500))
    session.stop()
    assert [c.text for c in finals(session)] == ["會議"]
    assert engine.closed.is_set()


def test_half_a_sample_at_the_end_of_the_file_waits_for_its_other_byte(
    tmp_path: Path, session: LiveSession
) -> None:
    whole = speech(1500).tobytes() + silence(1000).tobytes()
    path = tmp_path / "mic.pcm"
    path.write_bytes(whole[:20_001])
    wait_for(lambda: session.after(0) == [])
    with path.open("ab") as file:
        file.write(whole[20_001:])
    wait_for(lambda: bool(finals(session)))
    assert [c.text for c in finals(session)] == ["會議"]


def test_a_file_that_stops_growing_keeps_its_partial_open_until_the_stop(
    tmp_path: Path, session: LiveSession
) -> None:
    append(tmp_path / "mic.pcm", speech(1500))
    wait_for(lambda: bool(captions(session)))
    (partial,) = captions(session)
    assert not partial.final
    session.stop()
    (final,) = captions(session)
    assert final.final and final.id == partial.id


def test_a_crash_while_a_sentence_is_recognised_loses_nothing(
    tmp_path: Path, session: LiveSession, engine: FakeEngine
) -> None:
    engine.failures = 2
    append(tmp_path / "mic.pcm", speech(900, 6000))
    append(tmp_path / "mic.pcm", silence(1000))
    append(tmp_path / "mic.pcm", speech(900, 8000))
    append(tmp_path / "mic.pcm", silence(1000))
    wait_for(lambda: len(finals(session)) == 2)
    assert [c.text for c in finals(session)] == ["說話", "會議"]
    assert engine.starts == 3


def test_an_engine_that_dies_between_sentences_is_started_before_the_next_one(
    session: LiveSession, engine: FakeEngine
) -> None:
    engine.crash()
    wait_for(engine.alive)
    assert engine.starts == 2 and session.error is None


def test_an_engine_that_keeps_crashing_ends_the_session_with_a_message(
    tmp_path: Path, session: LiveSession, engine: FakeEngine
) -> None:
    engine.failures = 1000
    append(tmp_path / "mic.pcm", speech(1500))
    wait_for(lambda: session.ended)
    assert session.error is not None and session.error.code == "live_engine_lost"
    assert engine.closed.is_set()


def test_when_the_engine_falls_behind_partials_are_dropped_and_every_final_is_kept(
    tmp_path: Path, session: LiveSession, engine: FakeEngine
) -> None:
    engine.gate.clear()
    for who, track in enumerate(("mic", "system")):
        for level in (4000, 6000, 8000, 10000):
            append(tmp_path / f"{track}.pcm", voice(5000, level, who))
            append(tmp_path / f"{track}.pcm", silence(1000))
    engine.gate.set()
    wait_for(lambda: len(finals(session)) == 8)
    for track in (Track.MIC, Track.SYSTEM):
        texts = [c.text for c in finals(session) if c.track is track]
        assert texts == ["一", "說話", "會議", "軟件"]
    # At real-time speed these forty seconds have forty partials.
    assert len(engine.heard) <= 8 + 2


def test_a_partial_that_waited_too_long_does_not_replace_its_final(
    tmp_path: Path, engine: FakeEngine
) -> None:
    tracks = [tmp_path / "mic.pcm", tmp_path / "system.pcm"]
    append(tracks[0], voice(1500, 8000, who=1))
    append(tracks[1], voice(1500, 4000, who=2))
    engine.gate.clear()
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine))
    session.begin()
    assert engine.asked.wait(5)
    for path in tracks:
        append(path, silence(1000))
    engine.gate.set()
    wait_for(lambda: len(finals(session)) == 2)
    session.stop()
    assert [caption.final for caption in captions(session)] == [True, True]


def test_a_partial_that_turns_out_to_be_nothing_is_taken_back(
    tmp_path: Path, session: LiveSession
) -> None:
    append(tmp_path / "mic.pcm", speech(1500, 8000))
    wait_for(lambda: bool(captions(session)))
    # The louder end makes the fake engine hear no word in the whole.
    append(tmp_path / "mic.pcm", speech(2000, 12_000))
    append(tmp_path / "mic.pcm", silence(1000))
    wait_for(lambda: bool(finals(session)))
    (caption,) = captions(session)
    assert caption.final and caption.text == ""


def test_only_the_last_half_minute_before_the_start_is_captioned(
    tmp_path: Path, engine: FakeEngine
) -> None:
    append(tmp_path / "mic.pcm", speech(2000, 6000))
    append(tmp_path / "mic.pcm", silence(40_000))
    append(tmp_path / "mic.pcm", speech(2000, 8000))
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine))
    session.begin()
    session.wait_until_loaded()
    session.stop()
    assert [(c.text, c.start_ms // 1000) for c in finals(session)] == [("會議", 41)]


def test_a_model_that_cannot_load_is_reported_to_the_one_who_starts(
    tmp_path: Path, engine: FakeEngine
) -> None:
    engine.load = broken_load
    session = LiveSession(MeetingId("m1"), tmp_path, ears(engine))
    session.begin()
    with pytest.raises(AppError) as failure:
        session.wait_until_loaded()
    assert failure.value.code == "live_engine_failed"
    assert engine.closed.is_set()
