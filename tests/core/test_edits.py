"""What a person changed is still there after every kind of rerun."""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from backend.core import edits
from backend.core.model import (
    Origin,
    Speaker,
    SpeakerId,
    Step,
    Track,
    Transcript,
    Utterance,
    UtteranceId,
)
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


def test_a_deleted_item_follows_merges_cuts_and_joins(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, second = (line["id"] for line in utterances(api, meeting))
        minutes = api.detail(meeting)["minutes"]
        task = {"id": "a1", "text": "寫文件", "owner": "s2", "owner_text": None, "due": None}
        task |= {"status": "open", "evidence": [first], "origin": "model"}
        minutes["removed"]["action_items"] = [task]
        at = f"/meetings/{meeting}"
        api.call("PUT", f"{at}/minutes", minutes)

        def removed() -> dict[str, Any]:
            return api.detail(meeting)["minutes"]["removed"]["action_items"][0]

        assert removed() == task
        api.call("POST", f"{at}/utterances/{first}/split", {"at": 4, "new_id": "half"})
        assert removed()["evidence"] == [first, "half"]
        api.call("POST", f"{at}/utterances/half/join", {"next_id": second})
        api.call("POST", f"{at}/utterances/{first}/join", {"next_id": "half"})
        assert removed()["evidence"] == [first]
        api.call("POST", f"{at}/speakers/merge", {"from": "s2", "into": "s1"})
        assert removed()["owner"] == "s1"


def test_an_item_put_back_as_it_was_is_still_the_models(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        at = f"/meetings/{meeting}/minutes"
        before = api.detail(meeting)["minutes"]
        gone = before | {"decisions": []}
        gone["removed"] = before["removed"] | {"decisions": before["decisions"]}
        assert api.call("PUT", at, gone)["removed"]["decisions"] == before["decisions"]
        assert api.call("PUT", at, before) == before | {"summary_origin": "model"}


def test_a_proposal_turned_into_a_decision_is_the_persons_until_it_is_undone(
    tmp_path: Path,
) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        at = f"/meetings/{meeting}"
        minutes = api.detail(meeting)["minutes"]
        (item,) = minutes["decisions"]
        proposed = minutes | {"decisions": [], "proposals": [item]}
        api.call("PUT", f"{at}/wording", {"lines": [], "minutes": proposed})
        assert api.detail(meeting)["minutes"] == proposed

        turned = api.call("PUT", f"{at}/minutes", proposed | {"decisions": [item], "proposals": []})
        assert (turned["decisions"], turned["proposals"]) == ([{**item, "origin": "user"}], [])
        api.call("PUT", f"{at}/wording", {"lines": [], "minutes": proposed})
        assert api.detail(meeting)["minutes"] == proposed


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


TWO_PEOPLE = {Track.MIX: [(0, 2000, "先補文件好我來寫。"), (2000, 4000, "下週三交。")]}


def test_a_line_is_cut_in_two_and_each_half_has_its_own_speaker(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        line, after = utterances(api, meeting)
        at = f"/meetings/{meeting}/utterances"
        cut = api.call("POST", f"{at}/{line['id']}/split", {"at": 4, "new_id": "half"})
        first = {**line, "end_ms": 888, "text": "先補文件", "origin": "user"}
        second = {**first, "id": "half", "start_ms": 888, "end_ms": 2000, "text": "好我來寫。"}
        assert cut["utterances"] == [first, second, after]
        api.call("PATCH", f"{at}/half", {"speaker_id": "s2"})
        assert api.lines(meeting)[:2] == [("說話者 1", "先補文件"), ("說話者 2", "好我來寫。")]


def test_asking_twice_cuts_once(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        at = f"/meetings/{meeting}/utterances/{utterances(api, meeting)[0]['id']}/split"
        api.call("POST", at, {"at": 4, "new_id": "half"})
        once = api.detail(meeting)
        api.call("POST", at, {"at": 4, "new_id": "half"})
        assert api.detail(meeting) == once
        again = api.error("POST", at, {"at": 4, "new_id": "other"})
        assert again == (422, "nothing_to_split")
        assert api.detail(meeting) == once


@pytest.mark.parametrize("at", [0, 8, 9, 99])
def test_a_cut_with_no_words_on_one_side_is_refused(tmp_path: Path, at: int) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        before = api.detail(meeting)
        lines = f"/meetings/{meeting}/utterances"
        body = {"at": at, "new_id": "half"}
        first = before["transcript"]["utterances"][0]["id"]
        assert api.error("POST", f"{lines}/{first}/split", body) == (422, "nothing_to_split")
        assert api.error("POST", f"{lines}/gone/split", body) == (404, "utterance_not_found")
        assert api.detail(meeting) == before


def test_what_pointed_at_a_cut_line_points_at_both_halves(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, last = (u["id"] for u in utterances(api, meeting))
        minutes = api.detail(meeting)["minutes"]
        note = {"id": "n", "text": "文件", "evidence": [first, last], "origin": "user"}
        action = {"owner": None, "owner_text": None, "due": None, "status": "open"}
        minutes["open_questions"] = [note, {**note, "id": "q2", "evidence": [last]}]
        minutes["proposals"] = [note]
        minutes["removed"]["proposals"] = [{**note, "id": "gone"}]
        minutes["action_items"] = [{**note, **action}]
        chapter = {"id": "c", "title": "文件", "start_ms": 0, "end_ms": 4000}
        minutes["chapters"] = [{**chapter, "points": [note]}]
        api.call("PUT", f"/meetings/{meeting}/minutes", minutes)

        body = {"at": 4, "new_id": "half"}
        api.call("POST", f"/meetings/{meeting}/utterances/{first}/split", body)
        now = api.detail(meeting)["minutes"]
        both = [first, "half", last]
        assert [q["evidence"] for q in now["open_questions"]] == [both, [last]]
        assert now["action_items"][0]["evidence"] == both
        assert now["proposals"][0]["evidence"] == both
        assert now["removed"]["proposals"][0]["evidence"] == both
        assert now["chapters"][0]["points"][0]["evidence"] == both
        assert now["decisions"][0]["evidence"] == [first, "half"]
        assert now["decisions"][0]["origin"] == "model"
        assert api.call("PUT", f"/meetings/{meeting}/minutes", now) == now


@pytest.mark.parametrize("step", list(Step))
def test_a_cut_survives_a_rerun_from_any_step(tmp_path: Path, step: Step) -> None:
    engines = FakeEngines(said=TWO_PEOPLE)
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        at = f"/meetings/{meeting}/utterances"
        first = utterances(api, meeting)[0]["id"]
        api.call("POST", f"{at}/{first}/split", {"at": 4, "new_id": "half"})
        api.call("PATCH", f"{at}/half", {"speaker_id": "s2"})
        halves = utterances(api, meeting)[:2]

        engines.said = {Track.MIX: [(0, 2100, "先補文件，好，我來寫。"), (2100, 4000, "週三交。")]}
        engines.voices = [(0, 900, "X"), (900, 2000, "Y"), (2000, 4000, "X")]
        assert api.process(meeting, from_step=step.value)[0] == "done"
        now = utterances(api, meeting)
        assert now[:2] == halves
        assert len(now) == 3


def test_a_cut_keeps_the_lines_of_both_tracks_in_the_order_of_time(tmp_path: Path) -> None:
    engines = FakeEngines(
        said={Track.MIC: [(0, 4000, "我先說完換你說。")], Track.SYSTEM: [(1000, 1500, "嗯。")]},
        voices=[(1000, 1500, "A")],
    )
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(tone(4000), tone(4000))
        api.process(meeting)
        line = utterances(api, meeting)[0]["id"]
        body = {"at": 4, "new_id": "half"}
        api.call("POST", f"/meetings/{meeting}/utterances/{line}/split", body)
        assert [text for _, text in api.lines(meeting)] == ["我先說完", "嗯。", "換你說。"]


def test_a_line_is_not_cut_while_the_minutes_are_written(tmp_path: Path) -> None:
    engines = FakeEngines(said=TWO_PEOPLE, block="minutes")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
        assert engines.blocked.wait(10)
        line = utterances(api, meeting)[0]["id"]
        at = f"/meetings/{meeting}/utterances/{line}/split"
        assert api.error("POST", at, {"at": 4, "new_id": "half"}) == (409, "meeting_busy")
        engines.release.set()
        assert api.events(job)[-1][0] == "done"
        assert len(utterances(api, meeting)) == 2


def said(id: str, start: int, end: int, text: str, **change: Any) -> Utterance:
    line = Utterance(UtteranceId(id), start, end, SpeakerId("s1"), text, Track.MIX, Origin.MODEL)
    return replace(line, **change)


def transcript(*lines: Utterance) -> Transcript:
    return Transcript((Speaker(SpeakerId("s1"), "說話者 1", None),), lines)


def test_a_line_is_joined_with_the_next_one(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, second = utterances(api, meeting)
        api.call("PATCH", f"/meetings/{meeting}/utterances/{second['id']}", {"speaker_id": "s2"})
        at = f"/meetings/{meeting}/utterances/{first['id']}/join"
        now = api.call("POST", at, {"next_id": second["id"]})
        whole = {"end_ms": 4000, "text": "先補文件好我來寫。下週三交。", "origin": "user"}
        assert now["utterances"] == [{**first, **whole}]
        assert api.detail(meeting)["transcript"] == now


def test_asking_twice_joins_once(tmp_path: Path) -> None:
    three = {Track.MIX: [(0, 1000, "一。"), (2500, 3000, "二。"), (4500, 5000, "三。")]}
    with running(tmp_path / "data", FakeEngines(said=three)) as api:
        meeting = api.imported(tmp_path, ms=6000)
        api.process(meeting)
        first, second, _ = utterances(api, meeting)
        at = f"/meetings/{meeting}/utterances/{first['id']}/join"
        api.call("POST", at, {"next_id": second["id"]})
        once = api.detail(meeting)
        api.call("POST", at, {"next_id": second["id"]})
        assert api.detail(meeting) == once
        assert [text for _, text in api.lines(meeting)] == ["一。二。", "三。"]


def test_only_the_next_line_can_be_joined(tmp_path: Path) -> None:
    three = {Track.MIX: [(0, 1000, "一。"), (2500, 3000, "二。"), (4500, 5000, "三。")]}
    with running(tmp_path / "data", FakeEngines(said=three)) as api:
        meeting = api.imported(tmp_path, ms=6000)
        api.process(meeting)
        before = api.detail(meeting)
        first, second, third = (u["id"] for u in before["transcript"]["utterances"])
        at = f"/meetings/{meeting}/utterances"
        for line, other in [(first, third), (second, first), (first, first)]:
            refused = api.error("POST", f"{at}/{line}/join", {"next_id": other})
            assert refused == (409, "not_next_line")
        gone = api.error("POST", f"{at}/gone/join", {"next_id": first})
        assert gone == (404, "utterance_not_found")
        assert api.detail(meeting) == before


@pytest.mark.parametrize(
    ("text", "at"),
    [
        ("先補文件好我來寫。", 4),
        ("好 我來寫", 1),
        ("好 我來寫", 2),
        ("OK let us ship it", 2),
        ("OK let us ship it", 3),
        ("Kubernetes 的部分", 4),
        ("預算是 2026 年的", 6),
        ("𠮷野家好", 2),
    ],
)
def test_joining_the_halves_of_a_cut_takes_the_cut_back(tmp_path: Path, text: str, at: int) -> None:
    with running(tmp_path / "data", FakeEngines(said={Track.MIX: [(120, 2001, text)]})) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        before = api.detail(meeting)
        (line,) = before["transcript"]["utterances"]
        lines = f"/meetings/{meeting}/utterances/{line['id']}"
        api.call("POST", f"{lines}/split", {"at": at, "new_id": "half"})
        assert len(utterances(api, meeting)) == 2
        api.call("POST", f"{lines}/join", {"next_id": "half"})
        before["transcript"]["utterances"] = [{**line, "origin": "user"}]
        assert api.detail(meeting) == before


def test_cuts_of_cuts_are_taken_back_in_any_order() -> None:
    text = "OK let us ship 這一版 before 2026 ends"
    chance = random.Random(7)
    for _ in range(300):
        start = chance.randrange(5000)
        whole = said("u", start, start + chance.randrange(1500, 30_000), text)
        now = transcript(whole)
        for new_id in ("h1", "h2", "h3"):
            line = chance.choice(now.utterances)
            if len(line.text) > 1 and line.text[0].isalnum() and line.text[-1].isalnum():
                at = chance.randrange(1, len(line.text))
                now = edits.split_utterance(now, line.id, at, new_id)
        while len(now.utterances) > 1:
            i = chance.randrange(len(now.utterances) - 1)
            now = edits.join_utterances(now, now.utterances[i].id, now.utterances[i + 1].id)
        assert now == transcript(replace(whole, origin=Origin.USER))


@pytest.mark.parametrize(
    ("before", "after", "whole"),
    [
        ("我們先", "看預算。", "我們先看預算。"),
        ("let us", "ship it", "let us ship it"),
        ("Done.", "Next one", "Done. Next one"),
        ("我們用", "Kubernetes", "我們用Kubernetes"),
        ("用 API", "來接", "用 API來接"),
    ],
)
def test_how_the_words_of_two_lines_are_put_together(before: str, after: str, whole: str) -> None:
    two = transcript(said("a", 0, 900, before), said("b", 1000, 2000, after))
    assert edits.join_utterances(two, "a", "b").utterances == (
        said("a", 0, 2000, whole, origin=Origin.USER),
    )


def test_halves_that_got_new_words_are_put_together_as_words() -> None:
    cut = edits.split_utterance(transcript(said("a", 0, 2000, "先補好")), "a", 2, "b")
    cut = edits.edit_utterance(cut, "a", text="let us")
    cut = edits.edit_utterance(cut, "b", text="ship it")
    assert edits.join_utterances(cut, "a", "b").utterances[0].text == "let us ship it"


def test_a_line_that_ends_inside_the_one_before_does_not_shorten_it() -> None:
    two = transcript(said("a", 0, 3000, "我先說"), said("b", 1000, 2000, "好"))
    (whole,) = edits.join_utterances(two, "a", "b").utterances
    assert (whole.start_ms, whole.end_ms) == (0, 3000)


def test_a_cut_is_taken_back_across_a_word_of_the_other_side(tmp_path: Path) -> None:
    engines = FakeEngines(
        said={Track.MIC: [(0, 4000, "我先說完換你說。")], Track.SYSTEM: [(1000, 1500, "嗯。")]},
        voices=[(1000, 1500, "A")],
    )
    with running(tmp_path / "data", engines) as api:
        meeting = api.recorded(tone(4000), tone(4000))
        api.process(meeting)
        mine, theirs = utterances(api, meeting)
        at = f"/meetings/{meeting}/utterances/{mine['id']}"
        api.call("POST", f"{at}/split", {"at": 4, "new_id": "half"})
        other_side = api.error("POST", f"{at}/join", {"next_id": theirs["id"]})
        assert other_side == (409, "not_next_line")
        now = api.call("POST", f"{at}/join", {"next_id": "half"})
        assert now["utterances"] == [{**mine, "origin": "user"}, theirs]


def test_what_pointed_at_the_line_that_is_gone_points_at_the_kept_one(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(said=TWO_PEOPLE)) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, last = (u["id"] for u in utterances(api, meeting))
        minutes = api.detail(meeting)["minutes"]
        note = {"id": "n", "text": "文件", "evidence": [first, last], "origin": "user"}
        action = {"owner": None, "owner_text": None, "due": None, "status": "open"}
        minutes["open_questions"] = [note, {**note, "id": "q2", "evidence": [last]}]
        minutes["proposals"] = [note]
        minutes["removed"]["proposals"] = [{**note, "id": "gone"}]
        minutes["action_items"] = [{**note, **action}]
        chapter = {"id": "c", "title": "文件", "start_ms": 0, "end_ms": 4000}
        minutes["chapters"] = [{**chapter, "points": [note]}]
        minutes["terms"] = [{"text": "週三", "kind": "日期", "count": 1, "first": last}]
        api.call("PUT", f"/meetings/{meeting}/minutes", minutes)

        api.call("POST", f"/meetings/{meeting}/utterances/{first}/join", {"next_id": last})
        now = api.detail(meeting)["minutes"]
        assert [q["evidence"] for q in now["open_questions"]] == [[first], [first]]
        assert now["action_items"][0]["evidence"] == [first]
        assert now["proposals"][0]["evidence"] == [first]
        assert now["removed"]["proposals"][0]["evidence"] == [first]
        assert now["chapters"][0]["points"][0]["evidence"] == [first]
        assert now["terms"][0]["first"] == first
        assert now["decisions"][0]["origin"] == "model"
        assert api.call("PUT", f"/meetings/{meeting}/minutes", now) == now


@pytest.mark.parametrize("step", list(Step))
def test_a_joined_line_survives_a_rerun_from_any_step(tmp_path: Path, step: Step) -> None:
    engines = FakeEngines(said=TWO_PEOPLE)
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        first, last = (u["id"] for u in utterances(api, meeting))
        api.call("POST", f"/meetings/{meeting}/utterances/{first}/join", {"next_id": last})
        whole = utterances(api, meeting)
        engines.said = {Track.MIX: [(0, 2100, "先補文件，好，我來寫。"), (2100, 4000, "週三交。")]}
        engines.voices = [(0, 900, "X"), (900, 4000, "Y")]
        assert api.process(meeting, from_step=step.value)[0] == "done"
        assert utterances(api, meeting) == whole


def test_lines_are_not_joined_while_the_minutes_are_written(tmp_path: Path) -> None:
    engines = FakeEngines(said=TWO_PEOPLE, block="minutes")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        job = api.call("POST", f"/meetings/{meeting}/process")["job_id"]
        assert engines.blocked.wait(10)
        first, last = (u["id"] for u in utterances(api, meeting))
        at = f"/meetings/{meeting}/utterances/{first}/join"
        assert api.error("POST", at, {"next_id": last}) == (409, "meeting_busy")
        engines.release.set()
        assert api.events(job)[-1][0] == "done"
        assert len(utterances(api, meeting)) == 2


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
