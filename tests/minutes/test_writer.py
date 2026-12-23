from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest

from backend.core.errors import AppError
from backend.core.model import (
    ActionItem,
    ActionStatus,
    Chapter,
    ItemId,
    Minutes,
    Note,
    Origin,
    Removed,
    Span,
    SpeakerId,
    Transcript,
    UtteranceId,
)
from backend.core.ports import Cancelled
from backend.minutes.writer import Limits, write_minutes
from tests.minutes.fakes import Answer, FakeModel, decision, matters, meeting, notes, task

ONE_BLOCK = Limits(block_tokens=2000, overlap_tokens=100)
LINE_BLOCKS = Limits(block_tokens=30, overlap_tokens=5)
"""So small that every utterance of these tests is a block of its own."""


def write(
    transcript: Transcript,
    model: FakeModel,
    keep: Minutes | None = None,
    limits: Limits = ONE_BLOCK,
) -> Minutes:
    return write_minutes(
        transcript,
        model,
        keep=keep,
        progress=lambda fraction: None,
        cancel=threading.Event(),
        limits=limits,
    )


def kept(**parts: Any) -> Minutes:
    empty = Minutes("舊摘要", Origin.MODEL, (), (), (), (), ())
    return replace(empty, **parts)


PLAN = meeting(
    ("s1", "API 文件下週三前要給測試組。"),
    ("s2", "好，文件我來寫。"),
    ("s1", "伺服器就用新竹那台。"),
    ("s3", "公告請 Kevin 改，他今天沒來。"),
)


def test_items_point_at_the_utterances_the_model_named() -> None:
    model = FakeModel(
        [
            matters(
                [decision("伺服器用新竹那台", 3)],
                [task("寫 API 文件", 1, 2, owner="志豪", due="下週三")],
            )
        ]
    )
    minutes = write(PLAN, model)
    assert [(d.text, d.evidence) for d in minutes.decisions] == [("伺服器用新竹那台", ("u3",))]
    (item,) = minutes.action_items
    assert (item.text, item.owner, item.owner_text, item.due, item.evidence) == (
        "寫 API 文件",
        "s2",
        None,
        "下週三",
        ("u1", "u2"),
    )
    assert item.origin is Origin.MODEL


@pytest.mark.parametrize(
    "evidence",
    [(), (0,), (99,), (2,)],
    ids=["none", "zero", "past the end", "a line about something else"],
)
def test_a_decision_the_transcript_does_not_support_is_dropped(evidence: tuple[int, ...]) -> None:
    model = FakeModel([matters([decision("伺服器用新竹那台", *evidence)])])
    assert write(PLAN, model).decisions == ()


def test_a_decision_with_a_quote_nobody_said_is_dropped() -> None:
    model = FakeModel([matters([decision("伺服器用新竹那台", 3, quote="我們決定改用雲端主機")])])
    assert write(PLAN, model).decisions == ()


def test_the_quote_corrects_a_wrong_line_number() -> None:
    model = FakeModel([matters([decision("伺服器用新竹那台", 1, quote="伺服器就用新竹那台")])])
    (only,) = write(PLAN, model).decisions
    assert "u3" in only.evidence


@pytest.mark.parametrize("status", ["還沒決定", "被否決", "後來改掉"])
def test_only_settled_decisions_are_kept(status: str) -> None:
    model = FakeModel([matters([decision("伺服器用新竹那台", 3, status=status)])])
    assert write(PLAN, model).decisions == ()


@pytest.mark.parametrize("status", ["推掉", "開玩笑", "沒人接"])
def test_only_accepted_tasks_are_kept(status: str) -> None:
    model = FakeModel([matters(tasks=[task("寫 API 文件", 2, owner="志豪", status=status)])])
    assert write(PLAN, model).action_items == ()


@pytest.mark.parametrize(
    ("stage", "proposals"),
    [("只是提議", ["伺服器用新竹那台"]), ("平常的做法", []), ("在發問", [])],
)
def test_a_decision_nobody_made_is_no_decision(stage: str, proposals: list[str]) -> None:
    settled = matters([decision("決定伺服器用新竹那台", 3)])
    minutes = write(PLAN, FakeModel([settled], stage=lambda item: (stage, "")))
    assert minutes.decisions == minutes.open_questions == ()
    assert [(each.text, each.evidence, each.origin) for each in minutes.proposals] == [
        (text, ("u3",), Origin.MODEL) for text in proposals
    ]
    assert "新竹" not in minutes.summary


@pytest.mark.parametrize(
    ("words", "shown"), [("好，文件我來寫", True), ("對對對，好", False), ("", False)]
)
@pytest.mark.parametrize("status", ["只是建議", "平常的做法"])
def test_what_looked_like_a_suggestion_stays_when_the_talk_has_words_that_settle_it(
    status: str, words: str, shown: bool
) -> None:
    listed = matters(tasks=[task("寫 API 文件", 2, owner="志豪", status=status)])
    minutes = write(PLAN, FakeModel([listed], stage=lambda item: ("有人要做", words)))
    assert [each.text for each in minutes.action_items] == (["寫 API 文件"] if shown else [])


@pytest.mark.parametrize(("relation", "proposals"), [("都算數", ["伺服器放新竹"]), ("重複", [])])
def test_a_proposal_is_listed_unless_the_meeting_settled_it_elsewhere(
    relation: str, proposals: list[str]
) -> None:
    transcript = meeting(("s2", "建議伺服器放新竹。"), ("s1", "好，伺服器就用新竹那台。"))
    listed = matters(
        [decision("建議伺服器放新竹", 1, status="還沒決定"), decision("伺服器用新竹那台", 2)]
    )
    minutes = write(transcript, FakeModel([listed], relation=lambda earlier, later: relation))
    assert [each.text for each in minutes.decisions] == ["伺服器用新竹那台"]
    assert [each.text for each in minutes.proposals] == proposals
    assert minutes.open_questions == ()


def test_a_task_listed_among_the_decisions_is_only_a_task() -> None:
    model = FakeModel(
        [matters([decision("志豪寫 API 文件", 2)], [task("寫 API 文件", 2, owner="志豪")])]
    )
    minutes = write(PLAN, model)
    assert minutes.decisions == ()
    assert len(minutes.action_items) == 1


def test_a_result_listed_among_the_tasks_is_only_a_decision() -> None:
    both = matters([decision("伺服器用新竹那台", 3)], [task("伺服器改用新竹那台", 3)])
    minutes = write(PLAN, FakeModel([both], kind="決議"))
    assert [each.text for each in minutes.decisions] == ["伺服器用新竹那台"]
    assert minutes.action_items == ()


def test_an_answer_that_says_this_also_points_at_what_it_is_about() -> None:
    transcript = meeting(("s2", "舊的工單要不要搬？"), ("s1", "這個先放著，下次再討論。"))
    model = FakeModel(notes=[notes(("工單", [("舊的工單", [1])]), questions=[("工單搬移", [2])])])
    (question,) = write(transcript, model).open_questions
    assert question.evidence == ("u1", "u2")


@pytest.mark.parametrize(
    ("said", "owner", "owner_text"),
    [
        ("志豪", "s2", None),
        ("雅婷", "s3", None),
        ("Kevin", None, "Kevin"),
        ("王大明", None, None),
        ("不明", None, None),
        (None, None, None),
    ],
    ids=["a speaker", "part of a name", "not present", "nobody said it", "unknown", "nobody"],
)
def test_an_owner_is_a_speaker_or_somebody_who_was_named(
    said: str | None, owner: str | None, owner_text: str | None
) -> None:
    model = FakeModel([matters(tasks=[task("改公告", 4, owner=said)])])
    (item,) = write(PLAN, model).action_items
    assert (item.owner, item.owner_text) == (owner, owner_text)


def test_a_due_nobody_said_is_left_empty() -> None:
    model = FakeModel([matters(tasks=[task("寫 API 文件", 1, 2, due="2026-12-30")])])
    (item,) = write(PLAN, model).action_items
    assert item.due is None


def test_a_due_from_a_line_outside_the_evidence_is_left_empty() -> None:
    model = FakeModel([matters(tasks=[task("寫 API 文件", 2, due="下週三")])])
    (item,) = write(PLAN, model).action_items
    assert item.due is None


def test_a_reply_that_repeats_itself_gives_each_task_once() -> None:
    looped = [task("寫 API 文件", 2, owner="志豪"), task("改公告", 4, owner="Kevin")] * 5
    model = FakeModel([matters(tasks=looped)])
    assert [item.text for item in write(PLAN, model).action_items] == ["寫 API 文件", "改公告"]


def test_a_bad_reply_is_asked_again() -> None:
    good = matters([decision("伺服器用新竹那台", 3)])
    minutes = write(PLAN, FakeModel(["{ 壞掉", {"decisions": []}, good]))
    assert [d.text for d in minutes.decisions] == ["伺服器用新竹那台"]


def test_the_goodbyes_at_the_end_are_read_with_what_came_before() -> None:
    long = "這一段在談伺服器要放在新竹還是台中，兩邊的電費和頻寬都不一樣。"
    transcript = meeting(*[("s1", long)] * 6, ("s2", "散會。"))
    model = FakeModel()
    write(transcript, model, limits=Limits(block_tokens=120, overlap_tokens=30))
    with_goodbye = [asked for asked in model.requests if "散會。" in asked]
    assert with_goodbye
    assert all("伺服器" in asked.split("要整理的逐字稿：")[1] for asked in with_goodbye)


TWO_BLOCKS = meeting(
    ("s1", "第一件事，招牌換成藍色的那一款，大家都同意了。"),
    ("s2", "第二件事，倉庫的鑰匙放在櫃台的抽屜裡面。"),
)


def test_a_block_that_keeps_failing_is_a_gap_and_the_others_stay() -> None:
    good = matters([decision("招牌換成藍色", 1)])
    topic = notes(("招牌", [("招牌換成藍色", [1])]))
    model = FakeModel([good, "壞"], [topic, "壞"])
    minutes = write(TWO_BLOCKS, model, limits=LINE_BLOCKS)
    assert [d.text for d in minutes.decisions] == ["招牌換成藍色"]
    assert [(c.title, c.start_ms, c.end_ms) for c in minutes.chapters] == [("招牌", 0, 10_000)]
    assert minutes.gaps == (Span(10_000, 20_000),)
    assert minutes.summary == "這場會議談了招牌。決議：招牌換成藍色。"


def test_a_gap_is_gone_once_the_block_is_read() -> None:
    keep = kept(gaps=(Span(10_000, 20_000),))
    assert write(TWO_BLOCKS, FakeModel(), keep, LINE_BLOCKS).gaps == ()


def test_a_point_by_hand_stays_when_no_chapter_could_be_read() -> None:
    point = Note(ItemId("i2"), "Kevin 是行銷部的", (UtteranceId("u4"),), Origin.USER)
    old = Chapter(ItemId("i1"), "公告", 30_000, 40_000, (point,))
    good = matters([decision("伺服器用新竹那台", 3)])
    minutes = write(PLAN, FakeModel([good], ["壞"]), kept(chapters=(old,)))
    assert [(c.title, c.points) for c in minutes.chapters] == [("公告", (point,))]


def test_no_usable_reply_at_all_is_a_failure() -> None:
    with pytest.raises(AppError) as failure:
        write(PLAN, FakeModel(["壞"], ["壞"]))
    assert failure.value.code == "minutes_failed"


REVERSED = meeting(
    ("s1", "活動就訂六月一號開始，大家沒有意見吧。"),
    ("s2", "活動改成六月三號開始，一號那天不能出貨。"),
)


def test_a_later_decision_replaces_the_earlier_one_and_says_so() -> None:
    model = FakeModel(
        [
            matters([decision("活動六月一號開始", 1)]),
            matters([decision("活動改成六月三號開始", 1)]),
        ],
        relation=lambda earlier, later: "改掉",
    )
    (only,) = write(REVERSED, model, limits=LINE_BLOCKS).decisions
    assert only.text.startswith("活動改成六月三號開始")
    assert "活動六月一號開始" in only.text
    assert only.evidence == ("u1", "u2")


def test_two_decisions_that_both_hold_stay_two_when_nobody_took_the_first_one_back() -> None:
    transcript = meeting(
        ("s1", "新品這個月多做一點宣傳。"),
        ("s2", "舊的產品就降價，買新的送舊的。"),
    )
    model = FakeModel(
        [
            matters([decision("新品這個月加強宣傳", 1)]),
            matters([decision("舊產品降價並搭配新品贈送", 1)]),
        ],
        relation=lambda earlier, later: "改掉",
        taken_back=False,
    )
    texts = [each.text for each in write(transcript, model, limits=LINE_BLOCKS).decisions]
    assert texts == ["新品這個月加強宣傳", "舊產品降價並搭配新品贈送"]


@pytest.mark.parametrize(
    ("first", "change", "texts"),
    [
        (
            "活動六月一號開始",
            ("六月一號", "六月三號"),
            ["活動改到六月三號（取代先前的「活動六月一號開始」）"],
        ),
        (
            "活動六月一號開始",
            ("五月二十號", "六月三號"),
            ["活動六月一號開始", "活動改到六月三號"],
        ),
        ("活動在六月", ("六月", "六月三號"), ["活動改到六月三號"]),
    ],
    ids=["names both", "names a date the first one never had", "only adds the day"],
)
def test_a_change_has_to_name_what_it_changed(
    first: str, change: tuple[str, str], texts: list[str]
) -> None:
    model = FakeModel(
        [matters([decision(first, 1)]), matters([decision("活動改到六月三號", 1)])],
        relation=lambda earlier, later: "改掉",
        change=change,
    )
    assert [d.text for d in write(REVERSED, model, limits=LINE_BLOCKS).decisions] == texts


def test_a_replaced_decision_with_the_same_words_is_not_mentioned() -> None:
    model = FakeModel(
        [
            matters([decision("活動六月三號開始", 1)]),
            matters([decision("活動六月三號開始。", 1)]),
        ],
        relation=lambda earlier, later: "改掉",
    )
    (only,) = write(REVERSED, model, limits=LINE_BLOCKS).decisions
    assert only.text == "活動六月三號開始。"


def test_a_repeated_decision_is_one_with_all_evidence() -> None:
    model = FakeModel(
        [
            matters([decision("活動六月一號開始", 1)]),
            matters([decision("活動訂在六月開始", 1)]),
        ],
        relation=lambda earlier, later: "重複",
    )
    (only,) = write(REVERSED, model, limits=LINE_BLOCKS).decisions
    assert only.text == "活動訂在六月開始"
    assert only.evidence == ("u1", "u2")


def test_the_same_words_for_two_people_stay_two_tasks() -> None:
    transcript = meeting(("s1", "我寫週報。"), ("s2", "我也寫週報。"))
    model = FakeModel(
        [matters(tasks=[task("寫週報", 1, owner="美玲"), task("寫週報", 2, owner="志豪")])],
        relation=lambda earlier, later: "重複",
    )
    assert [item.owner for item in write(transcript, model).action_items] == ["s1", "s2"]


def test_a_task_called_off_later_is_gone() -> None:
    transcript = meeting(
        ("s3", "越南文的翻譯我去找翻譯社處理。"),
        ("s1", "越南文的翻譯不用找了，這件事取消。"),
    )
    model = FakeModel(
        [
            matters(tasks=[task("找翻譯社翻譯越南文", 1, owner="林雅婷")]),
            matters(withdrawn=[{"evidence": [1], "text": "越南文的翻譯取消"}]),
        ],
        relation=lambda earlier, later: "取消",
    )
    assert write(transcript, model, limits=LINE_BLOCKS).action_items == ()


BY_HAND = ActionItem(
    ItemId("i1"),
    "志豪寫 API 文件初稿",
    SpeakerId("s2"),
    None,
    "下週二",
    ActionStatus.DONE,
    (UtteranceId("u2"),),
    Origin.USER,
)


def test_what_the_person_wrote_stays_and_is_not_repeated() -> None:
    model = FakeModel(
        [
            matters(
                tasks=[
                    task("寫 API 文件", 1, 2, owner="志豪"),
                    task("改公告", 4, owner="Kevin"),
                ]
            )
        ],
        relation=lambda earlier, later: "重複",
    )
    minutes = write(PLAN, model, kept(action_items=(BY_HAND,)))
    assert minutes.action_items[0] == BY_HAND
    assert [item.text for item in minutes.action_items] == ["志豪寫 API 文件初稿", "改公告"]
    ids = [item.id for item in minutes.action_items]
    assert len(set(ids)) == 2


@pytest.mark.parametrize(
    ("line", "texts"),
    [(3, ["伺服器用台南那台"]), (1, ["伺服器用台南那台", "伺服器用新竹那台"])],
    ids=["the person put this line right", "said elsewhere in the meeting"],
)
def test_a_correction_by_hand_is_not_undone(line: int, texts: list[str]) -> None:
    by_hand = Note(ItemId("i6"), "伺服器用台南那台", (UtteranceId(f"u{line}"),), Origin.USER)
    model = FakeModel(
        [matters([decision("伺服器用新竹那台", 3)])],
        relation=lambda earlier, later: "改掉",
    )
    assert [d.text for d in write(PLAN, model, kept(decisions=(by_hand,))).decisions] == texts


def note(text: str, *lines: str, item_id: str = "i1") -> Note:
    return Note(ItemId(item_id), text, tuple(UtteranceId(line) for line in lines), Origin.MODEL)


def ask_nobody(earlier: str, later: str) -> str:
    raise AssertionError(f"no need to compare {earlier} and {later}")


def test_what_the_person_deleted_stays_away_and_stays_on_record() -> None:
    model = FakeModel(
        [
            matters(
                [decision("伺服器用新竹那台", 3)],
                [task("寫 API 文件", 2, owner="志豪"), task("改公告", 4, owner="Kevin")],
            )
        ],
        [notes(("文件", [("API 文件給測試組", [1])]), questions=[("公告誰來改", [4])])],
        relation=ask_nobody,
    )
    first = write(PLAN, model)
    assert len(first.action_items) == 2
    gone = Removed(
        first.chapters[0].points,
        first.decisions,
        first.action_items[:1],
        first.open_questions,
    )
    again = write(PLAN, model, replace(first, removed=gone))
    assert (again.decisions, again.open_questions, again.chapters[0].points) == ((), (), ())
    assert [item.text for item in again.action_items] == ["改公告"]
    assert again.removed == gone
    assert again.action_items[0].id not in {gone.decisions[0].id, gone.points[0].id}
    assert "伺服器用新竹那台" in first.summary
    assert "伺服器用新竹那台" not in again.summary


@pytest.mark.parametrize(
    ("deleted", "relation", "shown"),
    [
        (note("新竹的那台當伺服器", "u3"), "重複", False),
        (note("新竹的那台當伺服器", "u3"), "都算數", True),
        (note("伺服器用台南那台", "u3"), "改掉", True),
        (note("伺服器用新竹那 3 台", "u3"), "重複", False),
        (note("伺服器用新竹那台", "u1"), "重複", True),
        (note("伺服器用新竹那台。"), "都算數", False),
        (note("新竹的那台當伺服器"), "重複", True),
    ],
    ids=[
        "the same in other words",
        "something else about the same line",
        "the right place after a wrong one",
        "a number that only one of them states",
        "the same words elsewhere in the meeting",
        "the same words, and its line is gone",
        "other words, and its line is gone",
    ],
)
def test_only_the_same_matter_counts_as_deleted(deleted: Note, relation: str, shown: bool) -> None:
    model = FakeModel(
        [matters([decision("伺服器用新竹那台", 3)])], relation=lambda earlier, later: relation
    )
    minutes = write(PLAN, model, kept(removed=Removed(decisions=(deleted,))))
    assert [d.text for d in minutes.decisions] == (["伺服器用新竹那台"] if shown else [])


@pytest.mark.parametrize(
    ("owner", "owner_text", "due", "shown"),
    [
        ("s2", None, "下週三", False),
        ("s2", None, "下週三之前", False),
        (None, None, "下週三", False),
        (None, "志豪", "下週三", False),
        ("s1", None, "下週三", True),
        (None, "Kevin", "下週三", True),
        ("s2", None, "明天", True),
        ("s2", None, None, False),
    ],
    ids=[
        "the same",
        "the same date in other words",
        "no owner",
        "the name of the speaker",
        "another speaker",
        "another name",
        "another date",
        "no date",
    ],
)
def test_a_deleted_task_with_another_owner_or_date_is_not_this_one(
    owner: str | None, owner_text: str | None, due: str | None, shown: bool
) -> None:
    deleted = replace(
        BY_HAND,
        text="寫 API 文件",
        owner=SpeakerId(owner) if owner else None,
        owner_text=owner_text,
        due=due,
        status=ActionStatus.OPEN,
        origin=Origin.MODEL,
    )
    model = FakeModel(
        [matters(tasks=[task("寫 API 文件", 1, 2, owner="志豪", due="下週三")])],
        relation=lambda earlier, later: "重複",
    )
    minutes = write(PLAN, model, kept(removed=Removed(action_items=(deleted,))))
    assert bool(minutes.action_items) == shown


@pytest.mark.parametrize(
    ("due", "still_listed", "shown"),
    [(None, False, False), (None, True, True), ("下週三", False, False)],
    ids=["it was only a task", "it was a decision too", "the task had a date"],
)
def test_a_deleted_task_does_not_return_as_a_decision(
    due: str | None, still_listed: bool, shown: bool
) -> None:
    deleted = replace(
        BY_HAND,
        text="把伺服器放到新竹",
        owner=SpeakerId("s2"),
        owner_text=None,
        due=due,
        evidence=(UtteranceId("u3"),),
        origin=Origin.MODEL,
    )
    decided = replace(note("伺服器放在新竹", "u3"), origin=Origin.MODEL)
    keep = kept(
        decisions=(decided,) if still_listed else (), removed=Removed(action_items=(deleted,))
    )
    model = FakeModel(
        [matters([decision("伺服器放到新竹", 3)])], relation=lambda earlier, later: "重複"
    )
    assert bool(write(PLAN, model, keep).decisions) == shown


def test_a_decision_with_another_number_is_not_the_deleted_one() -> None:
    model = FakeModel(
        [matters([decision("活動六月三號開始", 2)])], relation=lambda earlier, later: "重複"
    )
    gone = Removed(decisions=(note("活動六月一號開始", "u2"), note("活動七月開始", "u2")))
    assert write(REVERSED, model, kept(removed=gone)).decisions


def test_a_deleted_task_does_not_return_as_a_decision_with_few_of_its_words() -> None:
    gone = replace(BY_HAND, text="志豪去搬機器到新竹", owner_text=None, due=None)
    gone = replace(gone, evidence=(UtteranceId("u3"),))
    relations = {"重複": 0, "都算數": 1}
    for relation, shown in relations.items():
        model = FakeModel([RUNS["decision"]], relation=lambda earlier, later, r=relation: r)
        minutes = write(PLAN, model, kept(removed=Removed(action_items=(gone,))))
        assert len(minutes.decisions) == shown


@pytest.mark.parametrize("deleted_from", ["decisions", "action_items"])
def test_a_deleted_item_does_not_return_as_a_proposal(deleted_from: str) -> None:
    text, lines = "把伺服器放到新竹", (UtteranceId("u3"),)
    task_by_hand = replace(BY_HAND, text=text, owner_text=None, due=None, evidence=lines)
    gone = (
        Removed(decisions=(note(text, "u3"),))
        if deleted_from == "decisions"
        else Removed(action_items=(task_by_hand,))
    )
    model = FakeModel(
        [matters([decision("伺服器放到新竹", 3, status="還沒決定")])],
        relation=lambda earlier, later: "重複",
    )
    assert write(PLAN, model, None).proposals
    assert write(PLAN, model, kept(removed=gone)).proposals == ()


def test_a_deleted_proposal_does_not_return_as_a_decision_or_a_task() -> None:
    gone = Removed(proposals=(note("把伺服器放到新竹", "u3"),))
    only_decision = matters([decision("伺服器放到新竹", 3)])
    only_task = matters(tasks=[task("伺服器放到新竹", 3)])
    for listed in (only_decision, only_task):
        model = FakeModel([listed], relation=lambda earlier, later: "重複")
        first, again = write(PLAN, model), write(PLAN, model, kept(removed=gone))
        assert len(first.decisions) + len(first.action_items) == 1
        assert again.decisions == again.action_items == ()


def test_what_the_person_wrote_down_as_settled_is_no_proposal() -> None:
    mine = replace(note("伺服器用新竹那台", "u3"), origin=Origin.USER)
    model = FakeModel(
        [matters([decision("伺服器放新竹那台", 3, status="還沒決定")])],
        relation=lambda earlier, later: "重複",
    )
    minutes = write(PLAN, model, kept(decisions=(mine,)))
    assert [each.text for each in minutes.decisions] == [mine.text]
    assert minutes.proposals == ()


NEW_SERVER = "伺服器放到新竹"
RUNS = {
    "decision": matters([decision(NEW_SERVER, 3)]),
    "task": matters(tasks=[task(NEW_SERVER, 3, owner="志豪", due="下週三")]),
    "proposal": matters([decision(NEW_SERVER, 3, status="還沒決定")]),
}
"""One matter, as the model may list it in one run or another."""


@pytest.mark.parametrize("run", list(RUNS))
@pytest.mark.parametrize("turned_into", ["decisions", "action_items"])
def test_what_the_person_turned_into_a_decision_or_a_task_is_there_once(
    turned_into: str, run: str
) -> None:
    mine: Note | ActionItem = replace(note(NEW_SERVER, "u3"), origin=Origin.USER)
    if turned_into == "action_items":
        lines = (UtteranceId("u3"),)
        mine = replace(BY_HAND, text="志豪把伺服器放到新竹", due="週五", evidence=lines)
    model = FakeModel([RUNS[run]], relation=lambda earlier, later: "重複")
    before = write(PLAN, model)
    assert len([*before.decisions, *before.action_items, *before.proposals]) == 1
    now = write(PLAN, model, kept(**{turned_into: (mine,)}))
    assert [*now.decisions, *now.action_items, *now.proposals] == [mine]


def test_a_decision_stays_beside_a_task_the_person_has_changed() -> None:
    decided = note(NEW_SERVER, "u3")
    mine = replace(BY_HAND, text="把伺服器放到新竹", evidence=(UtteranceId("u3"),))
    model = FakeModel([RUNS["decision"]], relation=lambda earlier, later: "重複")
    now = write(PLAN, model, kept(decisions=(decided,), action_items=(mine,)))
    assert ([each.text for each in now.decisions], now.action_items) == ([NEW_SERVER], (mine,))


def test_a_proposal_the_person_has_changed_stays_and_is_not_repeated() -> None:
    mine = replace(note("伺服器放到新竹機房", "u3"), origin=Origin.USER)
    model = FakeModel([RUNS["proposal"]], relation=lambda earlier, later: "重複")
    assert write(PLAN, model, kept(proposals=(mine,))).proposals == (mine,)


def test_a_deleted_proposal_stays_away() -> None:
    model = FakeModel([RUNS["proposal"]], relation=ask_nobody)
    first = write(PLAN, model)
    again = write(PLAN, model, kept(removed=Removed(proposals=first.proposals)))
    assert (len(first.proposals), again.proposals) == (1, ())


def test_an_item_the_person_left_in_the_list_is_not_taken_for_a_deleted_one() -> None:
    left, deleted = note("伺服器用新竹那台", "u3"), note("新竹的那台當伺服器", "u3", item_id="i2")
    point, deleted_point = note("公告請 Kevin 改", "u4"), note("Kevin 改公告", "u4", item_id="i4")
    model = FakeModel(
        [matters([decision("伺服器用新竹那台", 3)])],
        [notes(("公告", [("公告請 Kevin 改", [4])]))],
        relation=lambda earlier, later: "重複",
    )
    keep = kept(
        chapters=(Chapter(ItemId("i3"), "公告", 0, 40_000, (point,)),),
        decisions=(left,),
        removed=Removed(points=(deleted_point,), decisions=(deleted,)),
    )
    minutes = write(PLAN, model, keep)
    assert [d.text for d in minutes.decisions] == ["伺服器用新竹那台"]
    assert [p.text for p in minutes.chapters[0].points] == ["公告請 Kevin 改"]


def test_what_the_person_left_is_there_too_when_the_model_words_it_anew() -> None:
    left, deleted = note("伺服器放到新竹機房", "u3"), note("新竹那台要先測", "u3", item_id="i2")
    model = FakeModel([RUNS["decision"]], relation=lambda earlier, later: "重複")
    minutes = write(PLAN, model, kept(decisions=(left,), removed=Removed(decisions=(deleted,))))
    assert [d.text for d in minutes.decisions] == [NEW_SERVER]


def test_deleting_one_of_two_equal_items_keeps_the_other_when_the_lines_shift() -> None:
    left, deleted = note(NEW_SERVER, "u4"), note(NEW_SERVER, "u3", item_id="i2")
    keep = kept(decisions=(left,), removed=Removed(decisions=(deleted,)))
    model = FakeModel([matters([decision(NEW_SERVER, 2, 3)])])
    assert [d.text for d in write(PLAN, model, keep).decisions] == [NEW_SERVER]


def test_a_decision_deleted_with_what_it_replaced_stays_away() -> None:
    def model() -> FakeModel:
        return FakeModel(
            [
                matters([decision("活動六月一號開始", 1)]),
                matters([decision("活動改成六月三號開始", 1)]),
            ],
            relation=lambda earlier, later: "改掉",
        )

    first = write(REVERSED, model(), limits=LINE_BLOCKS)
    keep = replace(first, decisions=(), removed=Removed(decisions=first.decisions))
    assert write(REVERSED, model(), keep, LINE_BLOCKS).decisions == ()


def test_items_the_model_wrote_last_time_are_not_kept() -> None:
    old = Note(ItemId("i5"), "舊的決議", (UtteranceId("u1"),), Origin.MODEL)
    by_hand = Note(ItemId("i6"), "午餐由公司出錢", (), Origin.USER)
    minutes = write(PLAN, FakeModel(), kept(decisions=(old, by_hand)))
    assert minutes.decisions == (by_hand,)


def test_a_point_the_person_wrote_stays_in_the_chapter_of_its_time() -> None:
    point = Note(ItemId("i2"), "Kevin 是行銷部的", (UtteranceId("u4"),), Origin.USER)
    old = Chapter(ItemId("i1"), "舊標題", 30_000, 40_000, (point,))
    topics = notes(("文件", [("API 文件給測試組", [1])]), ("公告", [("公告請 Kevin 改", [4])]))
    minutes = write(PLAN, FakeModel(notes=[topics]), kept(chapters=(old,)))
    assert [chapter.title for chapter in minutes.chapters] == ["文件", "公告"]
    assert point in minutes.chapters[1].points


def test_a_summary_the_person_wrote_stays() -> None:
    keep = kept(summary="我自己寫的。", summary_origin=Origin.USER)
    minutes = write(PLAN, FakeModel(), keep)
    assert (minutes.summary, minutes.summary_origin) == ("我自己寫的。", Origin.USER)


def test_the_summary_says_only_what_checked_items_say() -> None:
    model = FakeModel(
        [matters([decision("伺服器用新竹那台", 3), decision("買三台印表機", 99)])],
        [notes(("公告", [("公告請 Kevin 改", [4])]), questions=[("公告什麼時候改？", [4])])],
    )
    assert write(PLAN, model).summary == (
        "這場會議談了公告。決議：伺服器用新竹那台。還沒有結論：公告什麼時候改。"
    )


def test_a_plan_that_was_overturned_stays_out_of_the_summary() -> None:
    transcript = meeting(("s1", "活動訂六月一號開始。"), ("s1", "活動改成六月三號開始。"))
    topic = notes(("活動日期", [("活動訂六月一號開始", [1])]))
    settled = matters([decision("活動訂六月一號開始", 1), decision("活動改成六月三號開始", 2)])
    minutes = write(
        transcript,
        FakeModel([settled], [topic], relation=lambda earlier, later: "改掉"),
    )
    (chapter,) = minutes.chapters
    assert [point.text for point in chapter.points] == ["活動訂六月一號開始"]
    assert "六月三號" in minutes.summary
    assert "六月一號" not in minutes.summary


def test_a_meeting_that_decided_nothing_is_summed_up_from_its_points() -> None:
    model = FakeModel(notes=[notes(("公告", [("公告請 Kevin 改", [4])]))])
    assert write(PLAN, model).summary == "這場會議談了公告。重點：公告請 Kevin 改。"


COLOURS = [f"第{n}間會議室漆成{colour}色" for n, colour in enumerate("紅橙黃綠藍靛紫黑白", 1)]


@pytest.mark.parametrize(
    ("chosen", "shown"),
    [({"chosen": [9, 2]}, [2, 9]), ("壞", [1, 2, 3, 4, 5, 6, 7])],
    ids=["the model's choice", "no usable choice"],
)
def test_the_summary_of_many_decisions_shows_some_and_says_so(
    chosen: Answer, shown: list[int]
) -> None:
    transcript = meeting(*(("s1", f"{text}。") for text in COLOURS))
    decided = matters([decision(text, n) for n, text in enumerate(COLOURS, 1)])
    minutes = write(transcript, FakeModel([decided], chosen=chosen))
    assert len(minutes.decisions) == 9
    assert f"共 9 項，這裡列出 {len(shown)} 項" in minutes.summary
    assert [n for n, text in enumerate(COLOURS, 1) if text in minutes.summary] == shown


def test_terms_are_counted_in_the_transcript() -> None:
    topics = notes(("文件", [("API 文件給測試組", [1])]), terms=["api", "Kubernetes"])
    transcript = meeting(("s1", "API 文件給測試組。"), ("s2", "API 跟 api 閘道都要寫。"))
    (term,) = write(transcript, FakeModel(notes=[topics])).terms
    assert (term.count, term.first) == (3, "u1")


def test_simplified_and_mainland_words_are_rewritten_unless_somebody_said_them() -> None:
    transcript = meeting(("s1", "伺服器的影片要換，用戶會看到。"))
    model = FakeModel([matters([decision("服务器的視頻要換，用戶會看到", 1)])])
    (only,) = write(transcript, model).decisions
    assert only.text == "伺服器的影片要換，用戶會看到"


def test_every_line_is_read_once_as_new() -> None:
    transcript = meeting(
        *[("s1", f"第{n}項的內容是編號{n}號的零件要重新檢查。") for n in range(40)]
    )
    model = FakeModel()
    write(transcript, model, limits=Limits(block_tokens=200, overlap_tokens=60))
    asked = [r.split("要整理的逐字稿：")[1] for r in model.requests if "action_items" in r]
    assert len(asked) > 3
    assert [sum(f"編號{n}號" in part for part in asked) for n in range(40)] == [1] * 40


def test_progress_rises_to_one() -> None:
    seen: list[float] = []
    write_minutes(
        PLAN,
        FakeModel(),
        keep=None,
        progress=seen.append,
        cancel=threading.Event(),
        limits=ONE_BLOCK,
    )
    assert seen == sorted(seen)
    assert seen[-1] == 1.0


def test_cancel_between_two_requests_stops_the_run() -> None:
    cancel = threading.Event()
    with pytest.raises(Cancelled):
        write_minutes(
            PLAN,
            FakeModel(),
            keep=None,
            progress=lambda fraction: cancel.set(),
            cancel=cancel,
            limits=ONE_BLOCK,
        )


STATUS = meeting(
    (
        "s1",
        "首先，後端的部分已經完成了大約八成，剩下的是會出報表和權限管理這兩個功能。前端的部分因為"
        "設計搞改了兩次，所以進度比較慢，預計還需要兩個星期。",
    ),
    ("s1", "所以整體來說，我們大概會比原本的計劃晚一個星期完成。"),
)


@pytest.mark.parametrize(
    "claim",
    ["後端進度較快，預計不會延誤總體進度", "後端的部分已經完成了九成"],
    ids=["denies what nobody denied", "a figure nobody said"],
)
def test_a_claim_that_its_long_line_does_not_make_reaches_neither_chapter_nor_summary(
    claim: str,
) -> None:
    said = "後端的部分已經完成了八成"
    minutes = write(STATUS, FakeModel(notes=[notes(("進度", [(claim, [1]), (said, [1])]))]))
    (chapter,) = minutes.chapters
    assert [point.text for point in chapter.points] == [said]
    assert claim not in minutes.summary


def test_a_point_that_its_own_line_does_not_make_is_dropped() -> None:
    transcript = meeting(
        ("s1", "兩萬筆舊工單就交給你囉。"), ("s2", "最好是啦。"), ("s1", "發布時間延一週。")
    )
    topic = notes(("工單", [("志豪願意搬舊工單", [2]), ("發布時間延一週", [3])]))
    (chapter,) = write(transcript, FakeModel(notes=[topic])).chapters
    assert [point.text for point in chapter.points] == ["發布時間延一週"]


def test_a_day_of_the_week_that_the_model_worked_out_is_left_out() -> None:
    lines = meeting(("s1", "搬家就訂七月二十五號。"), ("s2", "好，禮拜二再討論細節。"))
    found = decision("搬家日期是七月二十五號（週五），禮拜二（週二）討論細節", 1)
    minutes = write(lines, FakeModel([matters([found])]))
    assert [each.text for each in minutes.decisions] == [
        "搬家日期是七月二十五號，禮拜二（週二）討論細節"
    ]


def test_an_item_also_points_at_the_line_that_says_its_number() -> None:
    transcript = meeting(
        ("s1", "預算我建議一百二十萬。"), ("s2", "同意。"), ("s1", "好，預算就照這個。")
    )
    model = FakeModel([matters([decision("總預算 120 萬", 3)])])
    (only,) = write(transcript, model).decisions
    assert only.evidence == ("u1", "u3")


@pytest.mark.parametrize(
    ("said", "written", "shown"),
    [
        ("我們會晚一個星期完成。", "項目延後一星期完成", "專案延後一星期完成"),
        ("檢查項目要再加一欄。", "檢查項目要加一欄", "檢查項目要加一欄"),
        ("視訊會議改到早上。", "視頻會議改到早上", "視訊會議改到早上"),
        ("晚上的巡視要多幾趟。", "提高巡視頻率", "提高巡視頻率"),
        ("這個項目延後。", "這個項目延後", "這個項目延後"),
    ],
    ids=[
        "a project",
        "one of a list",
        "a call is no film",
        "how often somebody looks is no film",
        "what somebody said stays",
    ],
)
def test_mainland_words_become_taiwans(said: str, written: str, shown: str) -> None:
    model = FakeModel([matters([decision(written, 1, quote=said)])])
    (only,) = write(meeting(("s1", said)), model).decisions
    assert only.text == shown
