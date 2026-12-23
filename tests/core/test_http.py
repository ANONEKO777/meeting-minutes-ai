from __future__ import annotations

import io
import json
import re
import threading
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from fastapi import APIRouter
from fastapi.testclient import TestClient

from backend.api.auth import GuardConfig
from backend.core import codec
from backend.core.errors import AppError
from backend.core.model import Meeting, Minutes, Transcript
from backend.main import Part, create_app, make_services
from tests.core.support import TOKEN, Api, FakeEngines, running

SAMPLE = json.loads(
    (Path(__file__).parents[2] / "contract" / "detail.sample.json").read_text("utf-8")
)


def put_sample(api: Api, folder: Path) -> str:
    meeting = api.imported(folder)
    at = api.root / "meetings" / meeting
    head = {"schema_version": 1}
    for name in ("transcript", "minutes"):
        (at / f"{name}.json").write_text(json.dumps(head | SAMPLE[name]), "utf-8")
    facts = head | SAMPLE["meeting"] | {"id": meeting}
    (at / "meeting.json").write_text(json.dumps(facts), "utf-8")
    return meeting


def test_the_contract_sample_comes_back_as_it_is(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        found = api.detail(meeting)
        assert found == {**SAMPLE, "meeting": {**SAMPLE["meeting"], "id": meeting}}


@pytest.mark.parametrize(
    ("shape", "name"), [(Meeting, "meeting"), (Transcript, "transcript"), (Minutes, "minutes")]
)
def test_a_shape_with_a_missing_or_wrong_field_is_refused(shape: Any, name: str) -> None:
    good: dict[str, Any] = SAMPLE[name]
    codec.parse(shape, json.dumps(good).encode())
    for field in good:
        without = {k: v for k, v in good.items() if k != field}
        bad = [good | {field: 1 if field == "removed" else {"no": 1}}]
        if field not in ("removed", "gaps", "proposals"):
            bad.append(without)
        for each in bad:
            with pytest.raises(ValueError):
                codec.parse(shape, json.dumps(each).encode())


def test_minutes_from_before_the_later_fields_still_open(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        later = ("removed", "gaps", "proposals")
        old = {k: v for k, v in SAMPLE["minutes"].items() if k not in later}
        file = api.root / "meetings" / meeting / "minutes.json"
        file.write_text(json.dumps({"schema_version": 1} | old), "utf-8")
        lists = ("points", "decisions", "action_items", "open_questions", "proposals")
        nothing: dict[str, list[Any]] = {name: [] for name in lists}
        assert api.detail(meeting)["minutes"] == {**SAMPLE["minutes"], **old} | {
            "removed": nothing,
            "gaps": [],
            "proposals": [],
        }
        # Deletions were kept before there were proposals.
        del nothing["proposals"]
        file.write_text(json.dumps({"schema_version": 1} | old | {"removed": nothing}), "utf-8")
        assert api.detail(meeting)["minutes"]["removed"]["proposals"] == []


def test_every_request_needs_the_token(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        assert api.call("GET", "/health")["ok"] is True
        meeting = api.imported(tmp_path)
        api.process(meeting)
        bare = {"authorization": ""}
        for path in ("/api/health", f"/api/meetings/{meeting}", f"/api/meetings?token={TOKEN}"):
            answer = api.http.get(path, headers=bare)
            assert answer.status_code == 401
            assert answer.json()["error"]["code"] == "unauthorized"
        audio = f"/api/meetings/{meeting}/audio?token="
        assert api.http.get(audio + TOKEN, headers=bare).status_code == 200
        assert api.http.get(audio + "wrong", headers=bare).status_code == 401
        assert api.http.get("/api/health", headers={"host": "evil.example"}).status_code == 403
        assert api.http.get("/api/health", headers={"origin": "http://evil"}).status_code == 403


def test_the_window_may_call_every_method(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        asked = {
            "origin": "tauri://localhost",
            "access-control-request-method": "PATCH",
            "authorization": "",
        }
        answer = api.http.options("/api/meetings/x", headers=asked)
        assert answer.status_code == 204
        assert "PATCH" in answer.headers["access-control-allow-methods"]
        assert answer.headers["access-control-allow-origin"] == "tauri://localhost"


@pytest.mark.parametrize(
    ("asked", "status", "first", "length"),
    [
        (None, 200, 0, None),
        ("bytes=0-1", 206, 0, 2),  # what Safari asks first, to see whether ranges work
        ("bytes=0-", 206, 0, None),  # Chromium and GStreamer in WebKitGTK
        ("bytes=1000-1999", 206, 1000, 1000),
        ("bytes=-500", 206, -500, 500),
        ("bytes=1000-99999999", 206, 1000, None),
    ],
)
def test_audio_plays_from_anywhere(
    tmp_path: Path, asked: str | None, status: int, first: int, length: int | None
) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        whole = (api.root / "meetings" / meeting / "audio.wav").read_bytes()
        begin = first % len(whole)
        end = len(whole) if length is None else begin + length
        headers = {} if asked is None else {"range": asked}
        answer = api.http.get(f"/api/meetings/{meeting}/audio", headers=headers)
        assert answer.status_code == status
        assert answer.content == whole[begin:end]
        assert answer.headers["content-type"] == "audio/wav"
        assert answer.headers["accept-ranges"] == "bytes"
        assert answer.headers["content-length"] == str(end - begin)
        if status == 206:
            assert answer.headers["content-range"] == f"bytes {begin}-{end - 1}/{len(whole)}"
        head = api.http.head(f"/api/meetings/{meeting}/audio")
        assert (head.status_code, head.headers["content-length"]) == (200, str(len(whole)))


def test_a_range_past_the_end_is_refused(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = api.imported(tmp_path)
        api.process(meeting)
        asked = {"range": "bytes=99999999-"}
        answer = api.http.get(f"/api/meetings/{meeting}/audio", headers=asked)
        assert answer.status_code == 416


def test_meetings_are_listed_newest_first_and_one_can_be_deleted(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        made = [api.imported(tmp_path) for _ in range(3)]
        listed = [m["id"] for m in api.call("GET", "/meetings")["meetings"]]
        assert listed == made[::-1]
        api.call("DELETE", f"/meetings/{made[1]}", status=204)
        listed = [m["id"] for m in api.call("GET", "/meetings")["meetings"]]
        assert listed == [made[2], made[0]]
        assert not (api.root / "meetings" / made[1]).exists()
        assert api.error("GET", f"/meetings/{made[1]}") == (404, "meeting_not_found")


def test_a_damaged_meeting_does_not_hide_the_others(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        good, bad = api.imported(tmp_path), api.imported(tmp_path)
        (api.root / "meetings" / bad / "meeting.json").write_text("{", "utf-8")
        assert [m["id"] for m in api.call("GET", "/meetings")["meetings"]] == [good]
        assert api.error("GET", f"/meetings/{bad}") == (500, "file_damaged")


@pytest.mark.parametrize("name", ["..", "..%2F..", "%2e%2e", "a.b", "x" * 80, "不存在"])
def test_an_id_never_leaves_the_folder_of_meetings(tmp_path: Path, name: str) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        assert api.http.delete(f"/api/meetings/{name}").status_code in (404, 405)
        assert (api.root / "meetings").is_dir()


def test_import_says_what_is_wrong_with_a_file(tmp_path: Path) -> None:
    from backend.core import audio, processes

    text = tmp_path / "筆記.txt"
    text.write_text("不是聲音" * 100, "utf-8")
    silent = tmp_path / "無聲.mp4"
    ffmpeg = [str(audio.find_tool("ffmpeg")), "-v", "error", "-f", "lavfi"]
    made = [*ffmpeg, "-i", "color=s=16x16:d=1", str(silent)]
    assert processes.run(made, timeout_s=30).code == 0
    with running(tmp_path / "data", FakeEngines()) as api:
        for path, code in (
            (str(text), "audio_unreadable"),
            (str(silent), "no_audio_track"),
            (str(tmp_path / "沒有.wav"), "file_not_found"),
            ("relative.wav", "file_not_found"),
        ):
            assert api.error("POST", "/meetings/import", {"path": path})[1] == code
        assert api.call("GET", "/meetings") == {"meetings": []}


def export(api: Api, meeting: str, format: str) -> Any:
    answer = api.http.get(f"/api/meetings/{meeting}/export", params={"format": format})
    assert answer.status_code == 200, answer.text
    return answer


def test_subtitles(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        srt, vtt = (export(api, meeting, name).content.decode() for name in ("srt", "vtt"))
        assert srt.startswith(
            "1\n00:00:00,000 --> 00:00:06,200\n小王：這週先把 API 文件補齊，下週三給測試組。\n\n2\n"
        )
        assert "未知說話者：伺服器預算還沒確定。" in srt
        assert vtt.startswith("WEBVTT\n\n1\n00:00:00.000 --> 00:00:06.200\n小王：")
        assert srt.count("-->") == vtt.count("-->") == 3


def test_a_word_the_aligner_gave_no_length_can_still_be_read_as_a_subtitle(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        file = api.root / "meetings" / meeting / "transcript.json"
        transcript = json.loads(file.read_text("utf-8"))
        transcript["utterances"][0] |= {"start_ms": 1706, "end_ms": 1706}
        file.write_text(json.dumps(transcript), "utf-8")
        srt = export(api, meeting, "srt").content.decode()
        assert srt.startswith("1\n00:00:01,706 --> 00:00:02,406\n")


def test_the_mind_map_has_a_branch_for_each_part(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        text = export(api, put_sample(api, tmp_path), "mindmap.md").content.decode()
        assert re.findall(r"^#+ .*$", text, re.MULTILINE) == [
            "# 產品週會",
            "## 討論內容",
            "### API 文件",
            "## 決議",
            "## 待辦事項",
            "## 沒有整理成功的部分",
        ]
        assert "- 撰寫 API 文件（負責人：說話者 2，期限：下週三，未完成）" in text


def test_the_minutes_as_markdown_and_word_hold_the_same_things(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        api.call("PATCH", f"/meetings/{meeting}", {"title": "Q3/Q4 週會*"})
        text = export(api, meeting, "md")
        assert "Q3_Q4%20%E9%80%B1%E6%9C%83_.md" in text.headers["content-disposition"]
        plain = text.content.decode()
        assert plain.startswith("# Q3/Q4 週會\\*\n")
        document = Document(io.BytesIO(export(api, meeting, "docx").content))
        word = "\n".join(p.text for p in document.paragraphs)
        for part in (
            "本週先補齊 API 文件",
            "API 文件下週三交給測試組",
            "負責人：說話者 2",
            "伺服器預算是多少",
        ):
            assert part in plain
            assert part in word
        assert "[00:00:06] 說話者 2：好，那文件我來寫。" in word
        shown = plain.replace("\\", "")
        for text in (word, shown):
            assert "由電腦上的模型根據逐字稿整理，可能有錯" in text
            assert "00:00:13 到 00:00:21。這份紀錄可能漏掉" in text
            assert "API 文件下週三交給測試組 [00:00:00]" in text
            assert "下週三，未完成） [00:00:00] [00:00:06]" in text
            assert "伺服器預算已經確定" not in text


def test_the_files_say_that_nobody_was_seen_to_decide_a_proposal(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        document = Document(io.BytesIO(export(api, meeting, "docx").content))
        word = "\n".join(p.text for p in document.paragraphs)
        plain = export(api, meeting, "md").content.decode().replace("\\", "")
        for text in (word, plain):
            before, _, section = text.partition("有人提議，沒看到決定")
            assert "伺服器先租三個月" not in before
            assert "這些不是決議，也不是待辦" in section
            assert "伺服器先租三個月 [00:00:13]" in section
        assert "先租三個月" not in export(api, meeting, "mindmap.md").content.decode()
        api.call("PUT", f"/meetings/{meeting}/minutes", SAMPLE["minutes"] | {"proposals": []})
        assert "有人提議" not in export(api, meeting, "md").content.decode()


def test_minutes_with_nothing_missing_do_not_speak_of_gaps(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        api.call("PUT", f"/meetings/{meeting}/minutes", SAMPLE["minutes"] | {"gaps": []})
        for format in ("md", "mindmap.md"):
            assert "沒有整理成功" not in export(api, meeting, format).content.decode()


def test_nothing_to_export_yet(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines(minutes=False)) as api:
        meeting = api.imported(tmp_path)
        at = f"/meetings/{meeting}/export?format="
        assert api.error("GET", at + "srt") == (409, "no_transcript")
        api.process(meeting)
        assert api.error("GET", at + "mindmap.md") == (409, "no_minutes")
        assert api.error("GET", at + "pdf") == (422, "unknown_format")
        assert "逐字稿" in export(api, meeting, "md").content.decode()


def test_another_part_of_the_app_answers_behind_the_same_guard(tmp_path: Path) -> None:
    routes, stopped = APIRouter(prefix="/api/live"), threading.Event()

    @routes.get("/{meeting_id}/events")
    def events(meeting_id: str) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        raise AppError("live_not_started", "還沒有開始即時字幕。", status=404)

    services = make_services(tmp_path / "data")
    guard = GuardConfig(TOKEN, frozenset({"127.0.0.1"}))
    app = create_app(services, guard, [Part(routes, stopped.set)])
    with TestClient(app, base_url="http://127.0.0.1") as client:
        api: Any = client
        assert api.get("/api/live/m1/events").status_code == 401
        answer = api.get(f"/api/live/m1/events?token={TOKEN}")
        assert (answer.status_code, answer.json()["error"]["code"]) == (404, "live_not_started")
        assert not stopped.is_set()
    assert stopped.is_set()


def test_a_name_is_corrected_all_over_a_meeting_and_taken_back(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        before = api.detail(meeting)
        lines = [
            {"id": u["id"], "text": u["text"], "origin": u["origin"]}
            for u in before["transcript"]["utterances"]
        ]
        minutes = before["minutes"] | {"summary": "請鍾小明處理。"}
        corrected = [line | {"text": "請鍾小明處理。", "origin": "user"} for line in lines]

        said = api.call(
            "PUT", f"/meetings/{meeting}/wording", {"lines": corrected, "minutes": minutes}
        )
        after = api.detail(meeting)
        assert after["transcript"] == said
        assert {(u["text"], u["origin"]) for u in said["utterances"]} == {
            ("請鍾小明處理。", "user")
        }
        assert after["minutes"] == minutes, "the minutes stay the model's, so a run may renew them"

        api.call(
            "PUT",
            f"/meetings/{meeting}/wording",
            {"lines": lines, "minutes": before["minutes"]},
        )
        assert api.detail(meeting) == before


def test_a_correction_that_does_not_fit_the_meeting_changes_nothing(tmp_path: Path) -> None:
    with running(tmp_path / "data", FakeEngines()) as api:
        meeting = put_sample(api, tmp_path)
        before = api.detail(meeting)
        first = before["transcript"]["utterances"][0]["id"]
        minutes = before["minutes"] | {"summary": "別的摘要"}
        for line, answer in (
            ({"id": "gone", "text": "好", "origin": "user"}, (404, "utterance_not_found")),
            ({"id": first, "text": " ", "origin": "user"}, (422, "empty_line")),
            ({"id": first, "text": "好"}, (422, "invalid_request")),
        ):
            body = {"lines": [line], "minutes": minutes}
            assert api.error("PUT", f"/meetings/{meeting}/wording", body) == answer
        assert api.detail(meeting) == before


def test_a_meeting_that_is_being_processed_takes_no_correction(tmp_path: Path) -> None:
    engines = FakeEngines(block="asr mix")
    with running(tmp_path / "data", engines) as api:
        meeting = api.imported(tmp_path)
        api.call("POST", f"/meetings/{meeting}/process")
        assert engines.blocked.wait(10)
        body: dict[str, Any] = {"lines": [], "minutes": None}
        assert api.error("PUT", f"/meetings/{meeting}/wording", body) == (409, "meeting_busy")
        engines.release.set()
