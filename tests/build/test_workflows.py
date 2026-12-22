"""The workflows cost nothing and run only code that is pinned."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = sorted((Path(__file__).parents[2] / ".github" / "workflows").glob("*.yml"))
FREE_RUNNERS = {"windows-latest", "ubuntu-latest", "ubuntu-22.04", "macos-15"}

pytestmark = pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)


def test_uses_only_runners_that_are_free_for_a_public_repository(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    named = set(re.findall(r"\b(?:windows|ubuntu|macos)-[\w.-]+", text))
    assert named and named <= FREE_RUNNERS
    for value in re.findall(r"runs-on:\s*(.+)", text):
        assert value in FREE_RUNNERS or value == "${{ matrix.os }}"


def test_every_job_has_a_time_limit(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    limits = re.findall(r"^    timeout-minutes:", text, re.MULTILINE)
    assert len(limits) == text.count("runs-on:")


def test_every_action_is_pinned_to_a_commit(path: Path) -> None:
    for action in re.findall(r"uses:\s*(\S+)", path.read_text(encoding="utf-8")):
        assert action.startswith("./") or re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), action


def test_superseded_runs_stop_and_artifacts_expire_within_days(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "cancel-in-progress: true" in text
    uploads = text.count("actions/upload-artifact@")
    kept = [int(days) for days in re.findall(r"retention-days:\s*(\d+)", text)]
    assert len(kept) == uploads and all(days <= 5 for days in kept)
