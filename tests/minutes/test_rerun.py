"""Deleting, undoing and running again, through the HTTP app and the real writer. Only the engines
and the model are stand-ins."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.core.model import Minutes, Track, Transcript
from backend.minutes.writer import Limits, write_minutes
from tests.core.support import Api, FakeEngines, running
from tests.minutes.fakes import FakeModel, decision, matters, task

SAID = [(0, 2000, "先補文件。"), (2000, 4000, "好，我來改公告。")]


class WithWriter(FakeEngines):
    def write(
        self,
        transcript: Transcript,
        *,
        keep: Minutes | None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> Minutes:
        model = FakeModel([matters([decision("先補文件", 1)], [task("改公告", 2)])])
        return write_minutes(
            transcript, model, keep=keep, progress=progress, cancel=cancel, limits=Limits()
        )


def texts(minutes: dict[str, Any]) -> list[list[str]]:
    return [[item["text"] for item in minutes[name]] for name in ("decisions", "action_items")]


def delete_decision(api: Api, meeting: str) -> dict[str, Any]:
    """As the page does it: the item moves to what was removed."""
    minutes = api.detail(meeting)["minutes"]
    minutes["removed"]["decisions"] = minutes["decisions"]
    minutes["decisions"] = []
    return api.call("PUT", f"/meetings/{meeting}/minutes", minutes)


def test_a_deleted_decision_is_still_gone_after_two_more_runs(tmp_path: Path) -> None:
    with running(tmp_path / "data", WithWriter(said={Track.MIX: SAID})) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        assert texts(api.detail(meeting)["minutes"]) == [["先補文件"], ["改公告"]]
        delete_decision(api, meeting)
        for step in ("minutes", "asr"):
            assert api.process(meeting, from_step=step)[0] == "done"
            assert texts(api.detail(meeting)["minutes"]) == [[], ["改公告"]]


def test_an_undone_delete_comes_back_with_the_next_run_and_only_once(tmp_path: Path) -> None:
    with running(tmp_path / "data", WithWriter(said={Track.MIX: SAID})) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        before = api.detail(meeting)["minutes"]
        delete_decision(api, meeting)
        api.call("PUT", f"/meetings/{meeting}/minutes", before)
        api.process(meeting, from_step="minutes")
        after = api.detail(meeting)["minutes"]
        assert texts(after) == texts(before)
        assert after["removed"] == before["removed"]
