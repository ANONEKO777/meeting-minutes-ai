from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from backend.core import echo
from backend.core.errors import AppError
from backend.core.model import Step, Track
from tests.core.support import Api, FakeEngines, running, samples, tone, wait_for


def test_an_imported_meeting_becomes_a_transcript_and_minutes(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path, speaker_count=2)
        assert api.detail(meeting)["meeting"]["title"] == "週會 錄音"
        assert api.detail(meeting)["meeting"]["state"] == "ready"
        job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
        events = api.events(job)

        assert [kind for kind, _ in events[:2]] == ["status", "status"]
        assert events[-1][0] == "done"
        overall = [data["overall"] for kind, data in events if kind == "progress"]
        assert overall == sorted(overall)
        assert overall[-1] == 1.0
        assert {data["step"] for kind, data in events if kind == "progress"} == set(Step)
        assert api.events(job) == events

        found = api.detail(meeting)
        assert found["meeting"]["state"] == "done"
        assert found["meeting"]["duration_ms"] == 4000
        assert found["active_job"] is None
        assert api.lines(meeting) == [("說話者 1", "先補文件。"), ("說話者 2", "好，我來寫。")]
        assert engines.asked_people == [2]


def test_an_item_the_model_has_no_evidence_for_is_dropped(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        decisions = api.detail(meeting)["minutes"]["decisions"]
        assert [item["text"] for item in decisions] == ["先補文件"]


def test_a_second_run_does_nothing_again(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        before = api.detail(meeting)
        engines.ran.clear()
        assert api.process(meeting)[0] == "done"
        assert engines.ran == []
        assert api.detail(meeting) == before


@pytest.mark.parametrize(
    ("changed", "again"),
    [
        (Step.VAD, ["vad"]),
        (Step.ASR, ["asr mix"]),
        (Step.DIARIZE, ["diarize"]),
        (Step.MINUTES, ["minutes"]),
    ],
)
def test_a_changed_setting_repeats_its_step_only_when_nothing_else_differs(
    tmp_path: Path, changed: Step, again: list[str]
) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        engines.ran.clear()
        engines.keys[changed] = "2"
        api.process(meeting)
        assert engines.ran == again


def test_from_step_repeats_that_step_and_the_ones_after_it(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        engines.ran.clear()
        api.process(meeting, from_step="asr")
        assert engines.ran == ["asr mix", "diarize", "minutes"]


def test_a_new_number_of_people_tells_the_voices_apart_again(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        engines.ran.clear()
        api.call("PATCH", f"/meetings/{meeting}", {"speaker_count": 3})
        api.process(meeting)
        assert engines.ran[0] == "diarize"
        assert engines.asked_people == [None, 3]


def test_one_person_needs_no_diarizer(tmp_path: Path) -> None:
    engines = FakeEngines(fail={"diarize": AppError("diarizer_missing", "沒有模型")})
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path, speaker_count=1)
        assert api.process(meeting)[0] == "done"
        assert {name for name, _ in api.lines(meeting)} == {"說話者 1"}


def test_a_failed_run_says_why_and_goes_on_from_there(tmp_path: Path) -> None:
    engines = FakeEngines(fail={"diarize": AppError("diarizer_missing", "沒有模型")})
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        kind, data = api.process(meeting)
        assert kind == "failed"
        assert data["error"] == {"code": "diarizer_missing", "message": "沒有模型"}
        ended = api.detail(meeting)["meeting"]
        assert ended["state"] == "failed"
        assert ended["last_run"] == {"skipped": [], "problem": "沒有模型"}
        engines.fail.clear()
        engines.ran.clear()
        assert api.process(meeting)[0] == "done"
        assert engines.ran == ["diarize", "minutes"]


def test_without_a_minutes_writer_the_step_is_reported_as_skipped(tmp_path: Path) -> None:
    engines = FakeEngines(minutes=False)
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        kind, data = api.process(meeting)
        assert (kind, data["skipped"]) == ("done", ["minutes"])
        assert api.detail(meeting)["meeting"]["last_run"]["skipped"] == ["minutes"]
        assert api.detail(meeting)["minutes"] is None
        engines.minutes = True
        assert api.process(meeting)[1]["skipped"] == []
        assert api.detail(meeting)["meeting"]["last_run"] == {"skipped": [], "problem": None}
        assert api.detail(meeting)["minutes"]["summary"] == "摘要"


def test_a_recording_without_speech_is_a_failure_a_person_can_read(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(spans=[])) as api:
        kind, data = api.process(api.imported(tmp_path))
        assert (kind, data["error"]["code"]) == ("failed", "no_speech")


def test_cancel_stops_the_run_and_the_next_one_goes_on(tmp_path: Path) -> None:
    engines = FakeEngines(block="asr mix")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
        assert engines.blocked.wait(10)
        assert api.detail(meeting)["active_job"] == job
        assert api.error("POST", f"/meetings/{meeting}/process") == (409, "meeting_busy")
        assert api.error("DELETE", f"/meetings/{meeting}") == (409, "meeting_busy")
        api.call("POST", f"/jobs/{job}/cancel")
        assert api.events(job)[-1][0] == "cancelled"
        assert api.detail(meeting)["meeting"]["state"] == "ready"
        engines.block = None
        engines.ran.clear()
        assert api.process(meeting)[0] == "done"
        assert engines.ran == ["asr mix", "diarize", "minutes"]


def test_one_meeting_at_a_time_and_a_waiting_one_can_be_cancelled(tmp_path: Path) -> None:
    engines = FakeEngines(block="vad")
    with running(tmp_path / "data", engines) as api:
        first, second, third = (api.imported(tmp_path) for _ in range(3))
        running_job = api.call("POST", f"/meetings/{first}/process")["job_id"]
        assert engines.blocked.wait(10)
        waiting = api.call("POST", f"/meetings/{second}/process")["job_id"]
        dropped = api.call("POST", f"/meetings/{third}/process")["job_id"]
        api.call("POST", f"/jobs/{dropped}/cancel")
        assert api.events(dropped)[-1][0] == "cancelled"
        assert api.detail(third)["meeting"]["state"] == "ready"
        assert api.detail(second)["active_job"] == waiting
        assert engines.ran == ["vad"]
        engines.release.set()
        assert api.events(running_job)[-1][0] == "done"
        assert api.events(waiting)[-1][0] == "done"


def test_a_service_that_stops_mid_run_leaves_a_meeting_that_goes_on(tmp_path: Path) -> None:
    engines = FakeEngines(block="diarize")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.call("POST", f"/meetings/{meeting}/process")
        assert engines.blocked.wait(10)
    file = tmp_path / "data" / "meetings" / meeting / "meeting.json"
    file.write_text(file.read_text("utf-8").replace('"ready"', '"processing"'), "utf-8")
    engines.block = None
    engines.ran.clear()
    with running(tmp_path / "data", engines) as api:
        assert api.detail(meeting)["meeting"]["state"] == "ready"
        assert api.process(meeting)[0] == "done"
        assert engines.ran == ["diarize", "minutes"]


def two_track_engines() -> FakeEngines:
    return FakeEngines(
        said={
            Track.MIC: [(0, 2000, "我先說明。")],
            Track.SYSTEM: [(2000, 3000, "了解。"), (3000, 4000, "沒問題。")],
        },
        voices=[(2000, 3000, "A"), (3000, 4000, "B")],
    )


def test_a_recording_gives_the_microphone_to_one_person(tmp_path: Path) -> None:
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(tone(4000), tone(4000))
        assert api.detail(meeting)["meeting"]["duration_ms"] == 4000
        api.call("PATCH", f"/meetings/{meeting}", {"speaker_count": 3})
        assert api.process(meeting)[0] == "done"
        assert api.lines(meeting) == [
            ("我", "我先說明。"),
            ("說話者 1", "了解。"),
            ("說話者 2", "沒問題。"),
        ]
        assert engines.asked_people == [2]
        assert {p.name for p in (tmp_path / "data/meetings" / meeting / "cache").iterdir()} == {
            f"{step}.json" for step in Step
        }


def test_the_microphone_is_recognised_without_what_it_heard_of_the_computer(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(1)
    system = (rng.normal(size=20 * 16_000) * 3000).astype("<i2")
    mic = np.concatenate([np.zeros(1600, "<i2"), system[:-1600] // 2])
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(mic.tobytes(), system.tobytes())
        assert api.process(meeting)[0] == "done"
        assert np.array_equal(engines.heard[Track.SYSTEM], system)
        assert len(engines.heard[Track.MIC]) == len(mic)
        assert np.abs(engines.heard[Track.MIC][5 * 16_000 :]).max() < 100
        played = samples(tmp_path / "data" / "meetings" / meeting / "audio.wav")
        assert np.array_equal(played, system + mic)


def test_only_the_microphone_of_two_tracks_is_judged_by_what_the_computer_played(
    tmp_path: Path,
) -> None:
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        api.process(api.recorded(tone(4000), tone(4000)))
        api.process(api.recorded(tone(4000), b""))
    assert engines.played == ["system", None, None]


def test_nothing_is_left_of_the_computer_also_when_the_tracks_are_5_ms_off(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(1)
    loud = np.repeat(rng.choice([0.0, 0.3, 1.0], 200), 2400)
    colour = 0.85 ** np.arange(60)
    system = (np.convolve(rng.normal(size=len(loud)), colour)[: len(loud)] * loud * 1500).astype(
        "<i2"
    )
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(system[80:].tobytes(), system.tobytes())
        assert api.process(meeting)[0] == "done"
        assert not engines.heard[Track.MIC].any()


def test_a_microphone_track_longer_than_the_computer_sound_keeps_its_end(tmp_path: Path) -> None:
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        mic = tone(3001)
        api.process(api.recorded(mic, tone(1000)))
        assert engines.heard[Track.MIC][-1600:].tobytes() == mic[-3200:]


def test_new_settings_for_the_echo_repeat_only_what_heard_the_microphone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        recorded = api.recorded(tone(4000), tone(4000))
        alone = api.recorded(tone(4000), b"")
        for meeting in (recorded, alone):
            api.process(meeting)
        engines.ran.clear()
        monkeypatch.setattr(echo, "SETTINGS_KEY", "other")
        api.process(alone)
        assert engines.ran == []
        api.process(recorded)
        assert engines.ran == ["vad", "vad", "asr mic", "asr system"]


def test_loud_tracks_are_mixed_without_clipping_and_uneven_ones_to_the_longest(
    tmp_path: Path,
) -> None:
    with running(tmp_path / "data", two_track_engines()) as api:
        meeting = api.recorded(tone(1000, 30_000), tone(3000, 30_000) + b"\x01")
        assert api.process(meeting)[0] == "done"
        mixed = samples(tmp_path / "data" / "meetings" / meeting / "audio.wav")
        assert len(mixed) == 48_000
        assert int(np.abs(mixed.astype(np.int32)).max()) in range(32_700, 32_768)
        both, alone = mixed[4000:12_000], mixed[20_000:28_000]
        assert int(both.max()) == pytest.approx(2 * int(alone.max()), rel=0.01)


def test_a_recording_with_only_the_computer_sound_works(tmp_path: Path) -> None:
    engines = two_track_engines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(b"", tone(4000))
        assert api.process(meeting)[0] == "done"
        assert engines.ran == ["vad", "asr system", "diarize", "minutes"]


def test_an_empty_recording_says_so(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        kind, data = api.process(api.recorded(None, None))
        assert (kind, data["error"]["code"]) == ("failed", "recording_empty")


def test_a_meeting_that_is_still_recorded_is_not_processed(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        made = api.call("POST", "/meetings/record", {"title": "站會"})
        meeting = made["meeting"]["id"]
        assert made["meeting"]["state"] == "recording"
        assert Path(made["folder"]).is_dir()
        assert api.error("POST", f"/meetings/{meeting}/process") == (409, "still_recording")
        assert api.detail(meeting)["meeting"]["state"] == "recording"


def test_the_source_may_go_away_once_its_sound_was_taken(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        kept, lost = api.imported(tmp_path), api.imported(tmp_path)
        api.process(kept)
        (tmp_path / "週會 錄音.wav").unlink()
        assert api.process(kept, from_step="audio")[0] == "done"
        assert api.process(lost)[1]["error"]["code"] == "source_missing"


def test_a_damaged_result_is_made_again(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        engines.ran.clear()
        folder = tmp_path / "data" / "meetings" / meeting
        (folder / "cache" / "asr.json").write_text('{"fingerprint": "', "utf-8")
        (folder / "audio.wav").write_bytes((folder / "audio.wav").read_bytes()[:-100])
        assert api.process(meeting)[0] == "done"
        assert "asr mix" in engines.ran
        assert len(samples(folder / "audio.wav")) == 64_000


def test_live_captions_keep_a_run_waiting(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from backend.api.auth import GuardConfig
    from backend.main import create_app, make_services

    engines = FakeEngines()
    services = make_services(tmp_path / "data", ports=engines.ports)
    app = create_app(services, GuardConfig("t", frozenset({"127.0.0.1"})))
    headers = {"authorization": "Bearer t"}
    with TestClient(app, base_url="http://127.0.0.1", headers=headers) as client:
        api = Api(client, tmp_path)
        meeting = api.imported(tmp_path)
        with services.jobs.model_gate:
            job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
            api.call("PATCH", f"/meetings/{meeting}", {"title": "改名"})
            assert api.detail(meeting)["active_job"] == job
            assert engines.ran == []
        assert api.events(job)[-1][0] == "done"
        wait_for(lambda: api.detail(meeting)["active_job"] is None)
        assert api.detail(meeting)["meeting"]["title"] == "改名"
