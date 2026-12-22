"""What a person changed is still there after every kind of rerun."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from backend.core.model import Step, Track
from tests.core.support import Api, FakeEngines, running, tone


def utterances(api: Api, meeting: str) -> list[dict[str, Any]]:
    return api.detail(meeting)["transcript"]["utterances"]


@pytest.mark.parametrize("step", list(Step))
def test_edits_survive_a_rerun_from_any_step(tmp_path: Path, step: Step) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, second = utterances(api, meeting)
        at = f"/meetings/{meeting}"
        api.call("PATCH", f"{at}/speakers/s1", {"name": "小王"})
        api.call("PATCH", f"{at}/utterances/{first['id']}", {"text": "先補 API 文件。"})
        minutes = api.detail(meeting)["minutes"]
        added: dict[str, Any] = {
            "id": "mine",
            "text": "下週再談",
            "evidence": [],
            "origin": "model",
        }
        minutes["decisions"].append(added)
        api.call("PUT", f"{at}/minutes", minutes)

        engines.said = {Track.MIX: [(0, 2000, "先不文件。"), (2000, 4000, "好我來寫。")]}
        engines.voices = [(0, 2000, "X"), (2000, 4000, "Y")]
        assert api.process(meeting, from_step=step.value)[0] == "done"

        now = utterances(api, meeting)
        assert now[0] == {**first, "text": "先補 API 文件。", "origin": "user"}
        assert now[1]["id"] == second["id"]
        assert [name for name, _ in api.lines(meeting)] == ["小王", "說話者 2"]
        assert {**added, "origin": "user"} in api.detail(meeting)["minutes"]["decisions"]


def test_a_new_recognition_replaces_what_nobody_edited(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        edited = utterances(api, meeting)[1]["id"]
        api.call("PATCH", f"/meetings/{meeting}/utterances/{edited}", {"text": "我來寫文件。"})
        engines.said = {Track.MIX: [(0, 1900, "先補上文件。"), (2100, 3900, "好，我來寫。")]}
        api.process(meeting, from_step="asr")
        assert [text for _, text in api.lines(meeting)] == ["先補上文件。", "我來寫文件。"]


def test_merged_speakers_stay_merged_after_recognition_runs_again(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        at = f"/meetings/{meeting}"
        api.call("PATCH", f"{at}/speakers/s2", {"name": "小李"})
        api.call("POST", f"{at}/speakers/merge", {"from": "s2", "into": "s1"})
        assert {name for name, _ in api.lines(meeting)} == {"小李"}
        engines.said = {Track.MIX: [(0, 2000, "先補齊文件。"), (2000, 4000, "好的，我來寫。")]}
        api.process(meeting, from_step="asr")
        assert {name for name, _ in api.lines(meeting)} == {"小李"}


def test_asking_for_more_people_splits_a_speaker_and_keeps_the_name(tmp_path: Path) -> None:
    engines = FakeEngines(voices=[(0, 4000, "A")])
    engines.said = {Track.MIX: [(0, 2600, "先補文件，下週三交。"), (2600, 4000, "好，我來寫。")]}
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        api.call("PATCH", f"/meetings/{meeting}/speakers/s1", {"name": "小王"})
        api.call("PATCH", f"/meetings/{meeting}", {"speaker_count": 2})
        engines.voices = [(0, 2600, "B"), (2600, 4000, "A")]
        api.process(meeting)
        assert [name for name, _ in api.lines(meeting)] == ["小王", "說話者 2"]


def test_merging_moves_the_owner_of_an_action_item(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        minutes = api.detail(meeting)["minutes"]
        action = {"id": "a1", "text": "寫文件", "owner": "s2", "owner_text": None, "due": None}
        minutes["action_items"] = [{**action, "status": "open", "evidence": [], "origin": "user"}]
        api.call("PUT", f"/meetings/{meeting}/minutes", minutes)
        api.call("POST", f"/meetings/{meeting}/speakers/merge", {"from": "s2", "into": "s1"})
        found = api.detail(meeting)
        assert found["minutes"]["action_items"][0]["owner"] == "s1"
        assert [s["id"] for s in found["transcript"]["speakers"]] == ["s1"]


def test_changing_who_said_it(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first = utterances(api, meeting)[0]["id"]
        at = f"/meetings/{meeting}/utterances/{first}"
        api.call("PATCH", at, {"speaker_id": "s2"})
        assert api.lines(meeting)[0] == ("說話者 2", "先補文件。")
        api.call("PATCH", at, {"speaker_id": None})
        assert utterances(api, meeting)[0]["speaker_id"] is None
        assert utterances(api, meeting)[0]["origin"] == "user"
        assert api.error("PATCH", at, {"speaker_id": "s9"}) == (404, "speaker_not_found")


def test_saved_minutes_mark_only_what_the_person_changed(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        minutes = api.detail(meeting)["minutes"]
        assert api.call("PUT", f"/meetings/{meeting}/minutes", minutes) == minutes
        minutes["summary"] = "改過的摘要"
        saved = api.call("PUT", f"/meetings/{meeting}/minutes", minutes)
        assert (saved["summary_origin"], saved["decisions"][0]["origin"]) == ("user", "model")


def test_editing_while_the_minutes_are_written_is_kept(tmp_path: Path) -> None:
    engines = FakeEngines(block="minutes")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
        assert engines.blocked.wait(10)
        first = utterances(api, meeting)[0]["id"]
        api.call("PATCH", f"/meetings/{meeting}/utterances/{first}", {"text": "改過。"})
        merge = {"from": "s2", "into": "s1"}
        at = f"/meetings/{meeting}/speakers/merge"
        assert api.error("POST", at, merge) == (409, "meeting_busy")
        engines.release.set()
        assert api.events(job)[-1][0] == "done"
        assert utterances(api, meeting)[0]["text"] == "改過。"


@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"title": None},
        {"speaker_count": 0},
        {"speaker_count": "2"},
        {"state": "done"},
    ],
)
def test_a_meeting_refuses_values_it_cannot_have(tmp_path: Path, body: dict[str, Any]) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        before = api.detail(meeting)
        assert api.error("PATCH", f"/meetings/{meeting}", body) == (422, "invalid_request")
        assert api.detail(meeting) == before


def test_minutes_of_another_shape_are_refused_and_change_nothing(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        before = api.detail(meeting)["minutes"]
        for broken in ({}, {**before, "decisions": [{"id": "d"}]}, {**before, "summary": 1}):
            answer = api.error("PUT", f"/meetings/{meeting}/minutes", broken)
            assert answer == (422, "invalid_request")
        assert api.detail(meeting)["minutes"] == before


def test_a_speaker_of_a_recording_keeps_the_name_of_the_microphone(tmp_path: Path) -> None:
    engines = FakeEngines(
        said={Track.MIC: [(0, 2000, "我說。")], Track.SYSTEM: [(2000, 4000, "他說。")]},
        voices=[(2000, 4000, "A")],
    )
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(tone(4000), tone(4000))
        api.process(meeting)
        api.call("PATCH", f"/meetings/{meeting}/speakers/me", {"name": "阿明"})
        api.process(meeting, from_step="asr")
        assert [name for name, _ in api.lines(meeting)] == ["阿明", "說話者 1"]
