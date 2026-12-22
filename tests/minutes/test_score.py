"""The scorer has to see each kind of mistake, or its table means nothing."""

from __future__ import annotations

from backend.core.model import (
    ActionItem,
    ActionStatus,
    ItemId,
    Origin,
    SpeakerId,
    UtteranceId,
)
from tests.minutes.eval.meetings import FOLDER, load, with_noise
from tests.minutes.eval.score import compare

MEETING = load("dev-product")
SPEAKERS = {speaker.name: speaker.id for speaker in MEETING.transcript.speakers}


def item(text: str, line: int, owner: SpeakerId | None, due: str | None = None) -> ActionItem:
    evidence = (UtteranceId(f"u{line}"),)
    return ActionItem(
        ItemId("i"), text, owner, None, due, ActionStatus.OPEN, evidence, Origin.MODEL
    )


def test_each_kind_of_mistake_is_told_apart() -> None:
    score = compare(
        MEETING,
        "action_items",
        [
            item("修好登入導向", 7, SPEAKERS["美玲"], "週五"),
            item("再修一次登入導向", 8, SPEAKERS["志豪"], "週五"),
            item("申請試用帳號", 19, SPEAKERS["家瑜"], "下個月"),
            item("每天搬一千筆工單", 27, SPEAKERS["志豪"]),
            item("採購三台印表機", 3, SPEAKERS["志豪"]),
            item("串接先不排人", 23, None),
        ],
        MEETING.action_items,
    )
    assert score.found == ["A1", "A2"]
    assert [text[:2] for text in score.missed] == ["A3"]
    assert [text[:2] for text in score.wrong_owner] == ["A1"]
    assert [text[:2] for text in score.wrong_due] == ["A2"]
    assert len(score.repeated) == 1
    assert [text[:2] for text in score.trapped] == ["T3"]
    assert len(score.invented) == 1
    assert "印表機" in score.invented[0]


def test_the_right_words_at_the_wrong_place_are_not_found() -> None:
    far = item("申請試用帳號", 1, SPEAKERS["家瑜"])
    score = compare(MEETING, "action_items", [far], MEETING.action_items)
    assert score.found == []
    assert len(score.invented) == 1


def test_every_meeting_loads_and_noise_only_changes_words_and_speakers() -> None:
    names = [path.name.split(".")[0] for path in FOLDER.glob("*.key.json")]
    assert len(names) == 5
    for meeting in map(load, names):
        noisy = with_noise(meeting)
        assert [u.id for u in noisy.transcript.utterances] == [
            u.id for u in meeting.transcript.utterances
        ]
        assert any(u.speaker_id is None for u in noisy.transcript.utterances)
        assert not any("，" in u.text for u in noisy.transcript.utterances)
