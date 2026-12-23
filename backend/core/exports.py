"""The files a person takes out of a meeting. Pure, except that python-docx builds in memory."""

from __future__ import annotations

import io
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backend.core.errors import AppError
from backend.core.model import (
    ActionItem,
    ActionStatus,
    Meeting,
    Minutes,
    Note,
    SpeakerId,
    Transcript,
    Utterance,
)

_STATUS = {
    ActionStatus.OPEN: "未完成",
    ActionStatus.DONE: "已完成",
    ActionStatus.CANCELLED: "已取消",
}
_MARKDOWN = re.compile(r"([\\`*_\[\]<>|#])")
_LINE_START = re.compile(r"^(\d+)([.)])|^([-+=])", re.MULTILINE)
_NOT_IN_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_FONT = "Microsoft JhengHei"
_DRAFT = (
    "由電腦上的模型根據逐字稿整理，可能有錯。"
    "重要的決議和待辦，請依後面方括號裡的時間，對照文末的逐字稿。"
)
_PROPOSED = "這些不是決議，也不是待辦。會議上有人提過，但模型沒有看到有人決定，請對照逐字稿。"


@dataclass(frozen=True, slots=True)
class Content:
    meeting: Meeting
    transcript: Transcript
    minutes: Minutes | None

    def speaker(self, id: SpeakerId | None) -> str:
        found = next((s for s in self.transcript.speakers if s.id == id), None)
        return "未知說話者" if found is None else found.name or found.label

    def cited(self, text: str, item: Note | ActionItem) -> str:
        """With the times of its lines, written the way the transcript below writes them."""
        said = [
            f"[{_clock(u.start_ms)}]" for u in self.transcript.utterances if u.id in item.evidence
        ]
        return " ".join([text, *said])

    def gaps(self) -> list[str]:
        spans = () if self.minutes is None else self.minutes.gaps
        return [f"{_clock(span.start_ms)} 到 {_clock(span.end_ms)}" for span in spans]


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def _stamp(ms: int, separator: str) -> str:
    return f"{_clock(ms)}{separator}{ms % 1000:03}"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _escaped(text: str) -> str:
    plain = _MARKDOWN.sub(r"\\\1", _one_line(text))
    return _LINE_START.sub(lambda m: f"{m[1]}\\{m[2]}" if m[1] else f"\\{m[3]}", plain)


@dataclass(frozen=True, slots=True)
class _Line:
    """One line of the minutes, for whichever format draws it."""

    kind: str
    """`title`, `heading`, `subheading`, `text` or `item`."""
    text: str
    lead: str = ""
    """Set in bold before the text."""


def _action(content: Content, item: ActionItem) -> str:
    owner = item.owner_text if item.owner is None else content.speaker(item.owner)
    details = [f"負責人：{owner or '未定'}", f"期限：{item.due or '未定'}", _STATUS[item.status]]
    return f"{item.text}（{'，'.join(details)}）"


def _lines(content: Content) -> Iterator[_Line]:
    meeting, minutes = content.meeting, content.minutes
    yield _Line("title", meeting.title)
    held = datetime.fromisoformat(meeting.created_at)
    yield _Line("item", f"{held:%Y-%m-%d %H:%M}", "日期：")
    yield _Line("item", _clock(meeting.duration_ms), "長度：")
    people = "、".join(content.speaker(s.id) for s in content.transcript.speakers)
    yield _Line("item", people or "未知", "說話者：")
    if minutes is not None:
        yield _Line("item", _DRAFT, "整理方式：")
        if gaps := content.gaps():
            text = f"{'、'.join(gaps)}。這份紀錄可能漏掉這些時間談的事，請看逐字稿。"
            yield _Line("item", text, "沒有整理成功：")
        yield _Line("heading", "摘要")
        yield _Line("text", minutes.summary or "沒有摘要")
        sections = [
            ("決議", [content.cited(note.text, note) for note in minutes.decisions]),
            (
                "待辦事項",
                [content.cited(_action(content, item), item) for item in minutes.action_items],
            ),
        ]
        for name, items in sections:
            yield _Line("heading", name)
            yield from (_Line("item", text) for text in items or ["無"])
        if minutes.chapters:
            yield _Line("heading", "討論內容")
        for chapter in minutes.chapters:
            yield _Line("subheading", f"{chapter.title}（{_clock(chapter.start_ms)}）")
            yield from (_Line("item", point.text) for point in chapter.points)
        if minutes.open_questions:
            yield _Line("heading", "待確認的問題")
            yield from (
                _Line("item", content.cited(note.text, note)) for note in minutes.open_questions
            )
        if minutes.proposals:
            yield _Line("heading", "有人提議，沒看到決定")
            yield _Line("text", _PROPOSED)
            yield from (_Line("item", content.cited(note.text, note)) for note in minutes.proposals)
        if minutes.terms:
            yield _Line("heading", "名詞")
            yield _Line("text", "、".join(term.text for term in minutes.terms))
    yield _Line("heading", "逐字稿")
    for said in content.transcript.utterances:
        lead = f"[{_clock(said.start_ms)}] {content.speaker(said.speaker_id)}："
        yield _Line("text", said.text, lead)


_MARKS = {"title": "# ", "heading": "## ", "subheading": "### ", "text": "", "item": "- "}


def markdown(content: Content) -> bytes:
    out: list[str] = []
    before = ""
    for line in _lines(content):
        if out and not (line.kind == before == "item"):
            out.append("")
        lead = f"**{_escaped(line.lead)}** " if line.lead else ""
        out.append(f"{_MARKS[line.kind]}{lead}{_escaped(line.text)}")
        before = line.kind
    return ("\n".join(out) + "\n").encode()


def docx(content: Content) -> bytes:
    from docx import Document
    from docx.oxml.ns import qn

    document: Any = Document()
    for name in ("Normal", "Title", "Heading 1", "Heading 2"):
        style = document.styles[name]
        style.font.name = _FONT
        style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), _FONT)
    document.core_properties.title = _NOT_IN_XML.sub("", content.meeting.title)[:255]
    document.core_properties.author = ""
    styles = {"title": "Title", "heading": "Heading 1", "subheading": "Heading 2"}
    styles |= {"text": "Normal", "item": "List Bullet"}
    for line in _lines(content):
        paragraph = document.add_paragraph(style=styles[line.kind])
        if line.lead:
            paragraph.add_run(_NOT_IN_XML.sub("", line.lead)).bold = True
        paragraph.add_run(_NOT_IN_XML.sub("", line.text))
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


_SHOWN_MS = 700
"""The shortest time a caption can be read in. The aligner gives a 「嗯」 no length at all."""


def _cues(content: Content, separator: str, clean: Callable[[str], str]) -> str:
    def cue(number: int, said: Utterance) -> str:
        end_ms = max(said.end_ms, said.start_ms + _SHOWN_MS)
        times = f"{_stamp(said.start_ms, separator)} --> {_stamp(end_ms, separator)}"
        text = clean(_one_line(f"{content.speaker(said.speaker_id)}：{said.text}"))
        return f"{number}\n{times}\n{text}\n"

    return "\n".join(cue(n, said) for n, said in enumerate(content.transcript.utterances, 1))


def srt(content: Content) -> bytes:
    return _cues(content, ",", str).encode()


def vtt(content: Content) -> bytes:
    def clean(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    return f"WEBVTT\n\n{_cues(content, '.', clean)}".encode()


def mindmap(content: Content) -> bytes:
    """Headings and lists as Markmap draws them."""
    minutes = content.minutes
    if minutes is None:
        raise AppError("no_minutes", "這場會議還沒有會議紀錄，無法產生心智圖。", status=409)
    out = [f"# {_escaped(content.meeting.title)}"]
    if minutes.chapters:
        out.append("\n## 討論內容")
    for chapter in minutes.chapters:
        out.append(f"\n### {_escaped(chapter.title)}\n")
        out += [f"- {_escaped(point.text)}" for point in chapter.points]
    if minutes.decisions:
        out.append("\n## 決議\n")
        out += [f"- {_escaped(note.text)}" for note in minutes.decisions]
    if minutes.action_items:
        out.append("\n## 待辦事項\n")
        out += [f"- {_escaped(_action(content, item))}" for item in minutes.action_items]
    if gaps := content.gaps():
        out.append("\n## 沒有整理成功的部分\n")
        out += [f"- {gap}" for gap in gaps]
    return ("\n".join(out) + "\n").encode()


@dataclass(frozen=True, slots=True)
class Format:
    render: Callable[[Content], bytes]
    media_type: str


FORMATS: Mapping[str, Format] = {
    "md": Format(markdown, "text/markdown; charset=utf-8"),
    "docx": Format(docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "srt": Format(srt, "application/x-subrip; charset=utf-8"),
    "vtt": Format(vtt, "text/vtt; charset=utf-8"),
    "mindmap.md": Format(mindmap, "text/markdown; charset=utf-8"),
}

_NOT_IN_NAMES = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def file_name(meeting: Meeting, format: str) -> str:
    stem = _NOT_IN_NAMES.sub("_", meeting.title).strip(". ")[:100]
    return f"{stem or '會議紀錄'}.{format}"
