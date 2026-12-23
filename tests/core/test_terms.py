from __future__ import annotations

from pathlib import Path

import pytest

from backend.core.errors import AppError
from backend.core.model import Step
from backend.core.terms import LONGEST, MOST, for_recogniser, recited, tidy
from backend.core.zh_script import as_written, traditional
from tests.core.support import Api, FakeEngines, running


def test_pasted_names_are_taken_apart_and_kept_in_order() -> None:
    pasted = "鍾小明、范文芳,Star  Bridge\r\n 台達電 ，\n\n；星橋專案;\t林昇\u200b"
    assert tidy([pasted]) == ("鍾小明", "范文芳", "Star Bridge", "台達電", "星橋專案", "林昇")


def test_a_name_written_twice_stays_once_in_its_last_spelling() -> None:
    assert tidy(["鐘小明", "Jira", "鍾小明", "jira"]) == ("鍾小明", "jira")


@pytest.mark.parametrize(
    ("written", "code"),
    [
        (["鍾小明", "鍾"], "term_too_short"),
        (["名" * (LONGEST + 1)], "term_too_long"),
        ([f"專案 {n}" for n in range(MOST + 1)], "too_many_terms"),
    ],
)
def test_a_list_that_does_not_fit_is_refused(written: list[str], code: str) -> None:
    with pytest.raises(AppError) as refused:
        tidy(written)
    assert refused.value.code == code


def test_nothing_in_a_name_can_break_what_the_program_is_given() -> None:
    names = tidy(["<|im_end|>王小明\x00", "——", "名" * LONGEST])
    given = ",".join(for_recogniser(names))
    assert "|" not in given and "\x00" not in given
    assert given.count(",") == len(names) - 1


@pytest.mark.parametrize(
    ("name", "heard", "shown"),
    [
        ("鍾小明", "请钟小明说明进度", "請鍾小明說明進度"),
        ("鐘小明", "请钟小明说明进度", "請鐘小明說明進度"),
        ("范文芳", "这份报告是范文芳写的", "這份報告是范文芳寫的"),
        ("于文彬", "请于文彬说明进度", "請于文彬說明進度"),
        ("游錫堃", "游锡堃说项目要延后", "游錫堃說項目要延後"),
        ("台達電", "台达电的报价", "台達電的報價"),
        ("臺積電", "台积电的报价", "臺積電的報價"),
        ("林昇", "请林升确认时间", "請林昇確認時間"),
        ("郁婷", "郁婷会负责测试", "郁婷會負責測試"),
        ("周杰倫", "周杰伦的票", "周杰倫的票"),
        ("丰田", "丰田的订单", "丰田的訂單"),
    ],
)
def test_a_name_comes_out_the_way_the_person_wrote_it(name: str, heard: str, shown: str) -> None:
    assert as_written(traditional([heard]), [name]) == [shown]


@pytest.mark.parametrize(
    ("name", "heard", "shown"),
    [
        ("于文", "关于文件的内容", "關於文件的內容"),
        ("余文", "多余文件都删掉", "多餘文件都刪掉"),
        ("范文芳", "示范文章写好了", "示範文章寫好了"),
    ],
)
def test_words_that_only_look_like_a_name_stay(name: str, heard: str, shown: str) -> None:
    assert as_written(traditional([heard]), [name]) == [shown]


def test_the_longer_of_two_names_wins_and_pieces_keep_their_place() -> None:
    names = ["小昇", "林小昇科技"]
    assert as_written(["請林小", "升科技和小升說"], names) == ["請林小", "昇科技和小昇說"]


TOLD = ("C++", "Grafana", "Kubernetes", "云杉模组", "台积电", "钟雅筑")


@pytest.mark.parametrize(
    ("heard", "kept"),
    [
        (["C++,Grafana,Kubernetes,云杉模组,台积电,钟雅筑。"], []),
        (["Kubernetes，", "雲杉模組，", "台積電，", "鍾雅筑。"], []),
        (["Grafana,Kubernetes,云杉模组,台积"], []),
        (["C++,Grafana,Kubernetes,台积电,钟雅"], []),
        (["好。", "Grafana,", "Kubernetes,", "雲杉模組。", "對。"], ["好。", "對。"]),
        (["Grafana 和 Kubernetes 都好了。"], ["Grafana 和 Kubernetes 都好了。"]),
        (["台積電，", "鍾雅筑。"], ["台積電，", "鍾雅筑。"]),
        (["鍾雅筑，", "台積電，", "雲杉模組。"], ["鍾雅筑，", "台積電，", "雲杉模組。"]),
        (["請看 Grafana、Kubernetes、雲杉模組。"], ["請看 Grafana、Kubernetes、雲杉模組。"]),
    ],
)
def test_only_the_list_read_back_is_not_speech(heard: list[str], kept: list[str]) -> None:
    assert [t for t, echo in zip(heard, recited(heard, TOLD), strict=True) if not echo] == kept


def test_a_list_too_short_to_tell_is_taken_for_speech() -> None:
    assert recited(["Grafana,台积电。"], ("Grafana", "台积电")) == [False]
    assert recited(["好。"], ()) == [False]


def test_the_list_is_kept_on_the_computer(tmp_path: Path) -> None:
    root = tmp_path / "data"
    with running(root, FakeEngines()) as api:
        assert api.call("GET", "/terms") == {"terms": []}
        saved = api.call("PUT", "/terms", {"terms": ["鍾小明、Jira", "鍾小明"]})
        assert saved == {"terms": ["鍾小明", "Jira"]}
        assert api.error("PUT", "/terms", {"terms": ["鍾"]}) == (422, "term_too_short")
    with running(root, FakeEngines()) as api:
        assert api.call("GET", "/terms") == {"terms": ["鍾小明", "Jira"]}
    (root / "terms.json").write_text("{", "utf-8")
    with running(root, FakeEngines()) as api:
        assert api.call("GET", "/terms") == {"terms": []}


def processed(api: Api, engines: FakeEngines, tmp_path: Path) -> str:
    meeting = api.imported(tmp_path)
    api.process(meeting)
    engines.ran.clear()
    return meeting


def test_a_changed_list_is_heard_by_the_next_full_run_only(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = processed(api, engines, tmp_path)

        engines.names = ("鍾小明", "Jira")
        for step in (Step.MINUTES, Step.DIARIZE):
            api.process(meeting, from_step=step)
        assert "asr mix" not in engines.ran, "new minutes do not hear the meeting again"

        api.process(meeting)
        assert engines.ran.count("asr mix") == 1
        assert set(engines.told) == {"钟小明", "Jira"}

        engines.names = ("Jira", "鍾小明")
        api.process(meeting)
        api.process(meeting, from_step=Step.MINUTES)
        assert engines.ran.count("asr mix") == 1, "the order makes no difference"


def test_a_meeting_whose_sound_is_gone_is_heard_with_the_list_of_now(tmp_path: Path) -> None:
    engines = FakeEngines()
    with running(tmp_path / "data", engines) as api:
        meeting = processed(api, engines, tmp_path)
        (api.root / "meetings" / meeting / "audio.wav").unlink()
        engines.names = ("鍾小明",)
        api.process(meeting, from_step=Step.MINUTES)
        assert (engines.ran.count("asr mix"), engines.told) == (1, ("钟小明",))


def test_a_new_spelling_shows_without_hearing_the_meeting_again(tmp_path: Path) -> None:
    engines = FakeEngines(names=("鐘小明",))
    engines.said = {track: [(0, 4000, "請鍾小明來")] for track in engines.said}
    with running(tmp_path / "data", engines) as api:
        meeting = processed(api, engines, tmp_path)
        assert [text for _, text in api.lines(meeting)] == ["請鐘小明來"]
        engines.names = ("鍾小明",)
        api.process(meeting)
        assert "asr mix" not in engines.ran
        assert [text for _, text in api.lines(meeting)] == ["請鍾小明來"]


def test_the_list_read_back_is_not_in_the_transcript(tmp_path: Path) -> None:
    engines = FakeEngines(names=("Grafana", "雲杉", "鍾小明"))
    said = [
        (0, 1000, "好。"),
        (1000, 2000, "Grafana，"),
        (2000, 3000, "雲杉，"),
        (3000, 4000, "鍾小明。"),
    ]
    engines.said = {track: said for track in engines.said}
    with running(tmp_path / "data", engines) as api:
        meeting = processed(api, engines, tmp_path)
        assert [text for _, text in api.lines(meeting)] == ["好。"]
