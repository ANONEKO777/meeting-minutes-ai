import { describe, expect, it } from "vitest";
import { readCaption, readDetail, readItemId, readMinutes, readSpeakerId, readUtteranceId } from "../api/types";
import { putCaption } from "./captions";
import { addItem, citeBothHalves, citeKeptLine, cutAt, editItem, editLine, editSummary, joinLines, mergeOwner, mergeSpeakers, removeItem, renameSpeaker, restoreItem, splitLine, turnBack, turnItem } from "./edits";
import { correct, marker, reword, takeBack } from "./correct";
import { clock, fileName, nameOf, span, titleFromPath, when } from "./format";
import { type JobState, onJobEvent } from "./job";
import { findLines, lineAt, nextOf, pieces } from "./lines";
import { NO_SOUND, hear } from "./sound";
import { canRecord, planCapture } from "./sources";
import { readNotice } from "../api/shell";
import { layoutMindMap, textWidth, wrap } from "./mindmap";
import { speakerShares, talkPath } from "./stats";

const line = (id: string, start_ms: number, end_ms: number, speaker_id: string | null, text = "好") => ({ id, start_ms, end_ms, speaker_id, text, track: "mix", origin: "model" });
const note = (id: string, text: string, evidence: string[]) => ({ id, text, evidence, origin: "model" });

const detail = readDetail(
  {
    meeting: { id: "m", title: "週會", created_at: "2026-12-22T10:00:00+08:00", duration_ms: 60000, source: "imported", state: "done", speaker_count: null, series_id: null, last_run: null },
    transcript: {
      speakers: [
        { id: "a", label: "說話者 1", name: "小王" },
        { id: "b", label: "說話者 2", name: null },
        { id: "c", label: "說話者 3", name: null },
      ],
      utterances: [line("u1", 0, 10000, "a"), line("u2", 10000, 20000, "a"), line("u3", 22000, 27000, "b"), line("u4", 30000, 35000, "a"), line("u5", 40000, 50000, null)],
    },
    minutes: {
      summary: "",
      summary_origin: "model",
      chapters: [
        { id: "c1", title: "開場", start_ms: 0, end_ms: 21000, points: [note("p1", "先看進度", ["u1"])] },
        { id: "c2", title: "預算", start_ms: 21000, end_ms: 36000, points: [] },
      ],
      decisions: [note("d1", "預算延後決定", ["u3"]), note("d2", "手寫的決議", [])],
      action_items: [{ ...note("a1", "寫文件", ["u2"]), owner: "b", owner_text: null, due: null, status: "open" }],
      open_questions: [note("q1", "什麼時候交", ["u4"])],
      terms: [],
      removed: { points: [], decisions: [], action_items: [], open_questions: [], proposals: [] },
      gaps: [{ start_ms: 36000, end_ms: 50000 }],
      proposals: [note("r1", "文件先寫一半", ["u2"])],
    },
    active_job: null,
  },
  "detail",
);
const transcript = detail.transcript!;
const minutes = detail.minutes!;
const [a, b, c] = ["a", "b", "c"].map((s) => readSpeakerId(s, "id")) as [ReturnType<typeof readSpeakerId>, ReturnType<typeof readSpeakerId>, ReturnType<typeof readSpeakerId>];

describe("current line", () => {
  it.each([
    [-1, -1],
    [0, 0],
    [9999, 0],
    [10000, 1],
    [21000, 1],
    [99999, 4],
  ])("at %i ms it is line %i", (ms, index) => expect(lineAt(transcript.utterances, ms)).toBe(index));
  it("has no line in an empty transcript", () => expect(lineAt([], 5)).toBe(-1));
});

describe("search", () => {
  it("ignores case and width", () => {
    expect(findLines([{ text: "先補 ＡＰＩ 文件" }, { text: "預算" }], "api")).toEqual([0]);
    expect(pieces("先補 ＡＰＩ 文件", "api")).toEqual([
      { text: "先補 ", hit: false },
      { text: "ＡＰＩ", hit: true },
      { text: " 文件", hit: false },
    ]);
  });
  it("finds nothing for blanks and keeps the text whole", () => {
    expect(findLines([{ text: "a" }], "  ")).toEqual([]);
    expect(pieces("哈哈哈", "哈哈").map((p) => p.text).join("")).toBe("哈哈哈");
  });
});

describe("edits", () => {
  it("shows a new name everywhere and the label again when it is cleared", () => {
    const named = renameSpeaker(transcript, b, " 小陳 ");
    expect(nameOf(named.speakers, b)).toBe("小陳");
    expect(nameOf(renameSpeaker(named, b, " ").speakers, b)).toBe("說話者 2");
  });
  it("moves lines and action items to the speaker that stays", () => {
    const merged = mergeSpeakers(transcript, b, a);
    expect(merged.speakers.map((s) => s.id)).toEqual([a, c]);
    expect(merged.utterances.some((u) => u.speaker_id === b)).toBe(false);
    expect(mergeOwner(minutes, b, a).action_items[0]?.owner).toBe(a);
    expect(mergeSpeakers(transcript, a, a)).toBe(transcript);
  });
  it("marks a changed line as the person's and leaves the others alone", () => {
    const edited = editLine(transcript, readUtteranceId("u3", "id"), { text: "不好" });
    expect(edited.utterances[2]).toMatchObject({ text: "不好", origin: "user", speaker_id: "b" });
    expect(edited.utterances[1]).toBe(transcript.utterances[1]);
  });
  it("cuts only where both sides have words", () => {
    const text = "先補文件，好。";
    expect([0, 1, 4, 5, 6, 7].map((caret) => cutAt(text, caret)?.at ?? null)).toEqual([null, 1, 4, 5, null, null]);
    expect(cutAt("", 0)).toBeNull();
    expect(cutAt("  先補 ", 3)).toEqual({ text: "先補", at: 1 });
    expect(cutAt("𠮷野家好", 4)).toEqual({ text: "𠮷野家好", at: 3 });
  });
  it("gives each half its share of the time and keeps the lines in order", () => {
    const t = { ...transcript, utterances: [{ ...transcript.utterances[0]!, text: "𠮷野家好 我來寫" }, { ...transcript.utterances[1]!, start_ms: 4000, end_ms: 4500 }] };
    const half = readUtteranceId("half", "id");
    expect(splitLine(t, t.utterances[0]!.id, 5, half).utterances.map((u) => [u.id, u.start_ms, u.end_ms, u.text, u.origin])).toEqual([
      ["u1", 0, 6250, "𠮷野家好 ", "user"],
      ["u2", 4000, 4500, "好", "model"],
      ["half", 6250, 10000, "我來寫", "user"],
    ]);
  });
  it.each([
    ["先補文件好我來寫。", 4],
    ["好 我來寫", 1],
    ["好 我來寫", 2],
    ["OK let us ship it", 2],
    ["Kubernetes 的部分", 4],
    ["預算是 2026 年的", 6],
    ["𠮷野家好", 2],
  ])("joining the halves of %s cut at %i gives back the line", (text, at) => {
    const whole = { ...transcript.utterances[2]!, text, start_ms: 22120, end_ms: 24001 };
    const half = readUtteranceId("half", "id");
    const t = { ...transcript, utterances: transcript.utterances.map((u) => (u.id === whole.id ? whole : u)) };
    const cut = splitLine(t, whole.id, at, half);
    expect(cut.utterances).toHaveLength(6);
    expect(joinLines(cut, whole.id, half).utterances[2]).toEqual({ ...whole, origin: "user" });
  });
  it.each([
    ["我們先", "看預算。", "我們先看預算。"],
    ["let us", "ship it", "let us ship it"],
    ["我們用", "Kubernetes", "我們用Kubernetes"],
  ])("puts %s and %s together as %s, with the first line's id and speaker", (before, after, text) => {
    const [first, second, ...rest] = transcript.utterances.slice(2);
    const lines = [{ ...first!, text: before }, { ...second!, text: after }, ...rest];
    const joined = joinLines({ ...transcript, utterances: lines }, first!.id, second!.id);
    expect(joined.utterances).toEqual([{ ...first!, text, end_ms: second!.end_ms, origin: "user" }, ...rest]);
    expect(joinLines(joined, first!.id, second!.id)).toBe(joined);
  });
  it("joins within a track and counts what the other side said in between", () => {
    const [u1, u2, u3, u4] = transcript.utterances.map((u, i) => ({ ...u, track: i % 3 === 0 ? ("mic" as const) : ("system" as const) }));
    const lines = [u1!, u2!, u3!, u4!];
    expect(nextOf(lines, 0)).toEqual({ line: u4, passed: 2 });
    expect(nextOf([{ ...u1!, end_ms: 15000 }, u2!, u4!], 0)).toEqual({ line: u4, passed: 0 });
    expect(nextOf(lines, 1)).toEqual({ line: u3, passed: 0 });
    expect(nextOf(lines, 3)).toBeNull();
  });
  it("points at the kept line once", () => {
    const [u1, u2] = [readUtteranceId("u1", "id"), readUtteranceId("u2", "id")];
    const both = { ...citeBothHalves(minutes, u1, u2), terms: [{ text: "預算", kind: "", count: 1, first: u2 }] };
    const cited = citeKeptLine(both, u2, u1);
    expect(cited.chapters[0]?.points[0]).toMatchObject({ evidence: ["u1"], origin: "model" });
    expect(cited.action_items[0]?.evidence).toEqual(["u1"]);
    expect(cited.terms[0]?.first).toBe("u1");
  });
  it("points at both halves of a cut line and at nothing else new", () => {
    const cited = citeBothHalves(minutes, readUtteranceId("u1", "id"), readUtteranceId("half", "id"));
    expect(cited.chapters[0]?.points[0]).toMatchObject({ evidence: ["u1", "half"], origin: "model" });
    expect([cited.decisions, cited.action_items]).toEqual([minutes.decisions, minutes.action_items]);
  });
  it.each(["p1", "d1", "a1", "q1", "r1"])("edits %s wherever it is, and puts it back after a delete", (id) => {
    const item = readItemId(id, "id");
    const edited = editItem(minutes, item, { text: "改過" });
    const all = [...edited.decisions, ...edited.action_items, ...edited.open_questions, ...edited.proposals, ...edited.chapters.flatMap((c) => c.points)];
    expect(all.filter((n) => n.origin === "user").map((n) => [n.id, n.text])).toEqual([[id, "改過"]]);
    const { removed, ...rest } = removeItem(minutes, item);
    expect(JSON.stringify(rest)).not.toContain(`"${id}"`);
    expect(Object.values(removed).flat().map((n) => n.id)).toEqual([id]);
    expect(restoreItem({ ...rest, removed }, item, transcript)).toEqual(minutes);
  });
  it("puts a point back in the chapter of its time after the chapters were written again", () => {
    const point = readItemId("p1", "id");
    const later = { ...minutes.chapters[1]!, points: [{ ...minutes.decisions[0]!, id: readItemId("p9", "id") }] };
    const gone = { ...removeItem(minutes, point), chapters: [{ ...minutes.chapters[0]!, points: [] }, later] };
    expect(restoreItem(gone, point, transcript).chapters.map((c) => c.points.map((p) => p.id))).toEqual([["p1"], ["p9"]]);
    const none = { ...gone, chapters: [] };
    expect(restoreItem(none, point, transcript)).toBe(none);
  });
  it("keeps what was deleted pointing at the right line and owner", () => {
    const gone = removeItem(minutes, readItemId("a1", "id"));
    const [u1, u2] = [readUtteranceId("u1", "id"), readUtteranceId("u2", "id")];
    expect(mergeOwner(gone, b, a).removed.action_items[0]?.owner).toBe(a);
    expect(citeKeptLine(gone, u2, u1).removed.action_items[0]?.evidence).toEqual(["u1"]);
  });
  it.each([
    ["r1", "decisions", { decisions: ["r1", "d1", "d2"], action_items: ["a1"], proposals: [] }],
    ["r1", "action_items", { decisions: ["d1", "d2"], action_items: ["a1", "r1"], proposals: [] }],
    ["d1", "action_items", { decisions: ["d2"], action_items: ["a1", "d1"], proposals: ["r1"] }],
    ["a1", "decisions", { decisions: ["a1", "d1", "d2"], action_items: [], proposals: ["r1"] }],
  ] as const)("turns %s into one of the %s, where it belongs in time, and back", (id, to, lists) => {
    const item = readItemId(id, "id");
    const old = [...minutes.proposals, ...minutes.decisions, ...minutes.action_items].find((n) => n.id === id)!;
    const turned = turnItem(minutes, item, to, transcript);
    expect({ decisions: turned.decisions.map((n) => n.id), action_items: turned.action_items.map((n) => n.id), proposals: turned.proposals.map((n) => n.id) }).toEqual(lists);
    expect(turned[to].find((n) => n.id === id)).toMatchObject({ text: old.text, evidence: old.evidence, origin: "user" });
    expect(readMinutes(JSON.parse(JSON.stringify(turned)), "minutes")).toEqual(turned);
    expect(turnItem(turned, item, to, transcript)).toBe(turned);
    expect(turnBack(turned, item, minutes, transcript)).toEqual(minutes);
    const later = editSummary(turned, "後來寫的");
    expect(turnBack(later, item, minutes, transcript)).toEqual(editSummary(minutes, "後來寫的"));
  });
  it("points proposals at the right lines after a cut and a join", () => {
    const [u1, u2, half] = [readUtteranceId("u1", "id"), readUtteranceId("u2", "id"), readUtteranceId("half", "id")];
    const both = { ...minutes, removed: { ...minutes.removed, proposals: minutes.proposals } };
    for (const [now, wanted] of [
      [citeBothHalves(both, u2, half), ["u2", "half"]],
      [citeKeptLine(both, u2, u1), ["u1"]],
    ] as const) {
      expect([now.proposals[0]?.evidence, now.removed.proposals[0]?.evidence]).toEqual([wanted, wanted]);
    }
  });
  it("adds items that the backend's shape accepts", () => {
    const item = { id: readItemId("n1", "id"), text: "新的", evidence: [] };
    for (const place of [{ list: "decisions" }, { list: "action_items" }, { chapter: minutes.chapters[1]!.id }] as const) {
      const added = addItem(minutes, place, item);
      expect(readMinutes(JSON.parse(JSON.stringify(added)), "minutes")).toEqual(added);
      expect(JSON.stringify(added)).toContain('"新的"');
    }
  });
});

describe("statistics", () => {
  it("joins lines that follow each other into one turn", () => {
    expect(speakerShares(transcript)).toEqual([
      { speaker_id: "a", ms: 25000, turns: 2, longest_ms: 20000, share: 0.625 },
      { speaker_id: null, ms: 10000, turns: 1, longest_ms: 10000, share: 0.25 },
      { speaker_id: "b", ms: 5000, turns: 1, longest_ms: 5000, share: 0.125 },
    ]);
    expect(speakerShares({ speakers: [], utterances: [] })).toEqual([]);
  });
  it("draws one stroke for each stretch of talk", () => expect(talkPath(transcript.utterances, a)).toBe("M0.0 0H20.0M30.0 0H35.0"));
});

describe("mind map", () => {
  const map = layoutMindMap({ ...detail, title: "週會" });
  const at = (id: string) => map.nodes.find((n) => n.id === id)!;

  it("puts each decision and action item outside the chapter where it was said", () => {
    const side = (id: string) => Math.sign(at(id).x - at("root").x);
    expect(side("d1")).toBe(side("c2"));
    expect(side("a1")).toBe(side("c1"));
    expect(at("a1").full).toBe("說話者 2：寫文件");
    expect(at("rest").full).toBe("其他");
    expect(at("d2").start_ms).toBeNull();
    expect(at("d1").start_ms).toBe(22000);
  });
  it("shows a part that could not be read, in its place", () => {
    expect(at("gap-36000")).toMatchObject({ full: "0:36 到 0:50 沒有整理成功", start_ms: 36000 });
  });
  it("keeps every node inside the picture and apart from the others, even when it is large", () => {
    const big = {
      ...minutes,
      chapters: Array.from({ length: 14 }, (_, i) => ({
        ...minutes.chapters[0]!,
        id: readItemId(`c${i}`, "id"),
        title: `第 ${i} 章 ${"很長的標題".repeat(i % 4)}`,
        points: Array.from({ length: i % 6 }, (_, k) => ({ ...minutes.decisions[0]!, id: readItemId(`p${i}-${k}`, "id"), text: "討論內容 with English words ".repeat(1 + (k % 5)) })),
      })),
    };
    const { nodes, width, height } = layoutMindMap({ transcript, minutes: big, title: "三小時的工作坊" });
    for (const n of nodes) expect(n.x >= 0 && n.y >= 0 && n.x + n.w <= width && n.y + n.h <= height).toBe(true);
    const overlap = nodes.flatMap((p, i) => nodes.slice(i + 1).filter((q) => p.x < q.x + q.w && q.x < p.x + p.w && p.y < q.y + q.h && q.y < p.y + p.h).map((q) => [p.id, q.id]));
    expect(overlap).toEqual([]);
  });
  it("shows only the title when there are no minutes", () => expect(layoutMindMap({ transcript, minutes: null, title: "週會" }).nodes).toHaveLength(1));
  it("breaks lines between words and cuts what does not fit", () => {
    expect(wrap("API gateway 文件", 80)).toEqual(["API", "gateway 文", "件"]);
    const cut = wrap("會議".repeat(60), 130);
    expect(cut).toHaveLength(3);
    expect(cut.every((l) => textWidth(l) <= 130)).toBe(true);
    expect(cut[2]).toMatch(/…$/);
  });
});

describe("captions", () => {
  const caption = (id: string, start_ms: number, text: string, final: boolean) => readCaption({ id, track: "mic", start_ms, end_ms: start_ms + 1000, text, final }, "caption");
  it("replaces a draft, keeps time order, and never goes back to a draft", () => {
    const events = [caption("1", 0, "大", false), caption("2", 5000, "嗨", false), caption("1", 0, "大家好", true), caption("3", 3000, "早", true), caption("1", 0, "大", false)];
    expect(events.reduce(putCaption, [] as ReturnType<typeof putCaption>).map((c) => c.text)).toEqual(["大家好", "早", "嗨"]);
  });
  it("takes a draft away when the finished version has no words", () => {
    const events = [caption("1", 0, "大家好", true), caption("2", 3000, "嗯", false), caption("2", 3000, "", true), caption("3", 6000, "", true)];
    expect(events.reduce(putCaption, [] as ReturnType<typeof putCaption>).map((c) => c.id)).toEqual(["1"]);
  });
});

describe("job events", () => {
  it("follows a run to its failure, with the reason in either error shape", () => {
    const start: JobState = { kind: "queued" };
    expect(onJobEvent(start, "status", { status: "queued" })).toBe(start);
    expect(onJobEvent(start, "status", { status: "running" })).toMatchObject({ kind: "running", overall: 0 });
    const running = onJobEvent(start, "progress", { step: "asr", fraction: 0.5, overall: 0.3 });
    expect(running).toEqual({ kind: "running", step: "asr", fraction: 0.5, overall: 0.3 });
    expect(onJobEvent(running, "done", { skipped: ["diarize"] })).toEqual({ kind: "done" });
    expect(onJobEvent(running, "failed", { error: { code: "x", message: "記憶體不足" } })).toEqual({ kind: "failed", message: "記憶體不足" });
    expect(onJobEvent(running, "failed", { code: "x", message: "記憶體不足" })).toEqual({ kind: "failed", message: "記憶體不足" });
  });
});

describe("format", () => {
  it("writes times and names the way people read them", () => {
    expect([clock(0), clock(247_000), clock(3_847_000)]).toEqual(["0:00", "4:07", "1:04:07"]);
    expect([span(20_000), span(2_700_000), span(10_800_000), span(11_100_000)]).toEqual(["20 秒", "45 分", "3 小時", "3 小時 5 分"]);
    const now = new Date(2026, 11, 22, 18, 0);
    expect(when(new Date(2026, 11, 21, 9, 5).toISOString(), now)).toBe("昨天 09:05");
    expect(when(new Date(2026, 11, 8, 9, 5).toISOString(), now)).toBe("12/8（二）09:05");
    expect(titleFromPath("C:\\錄音\\週會 12.22.m4a")).toBe("週會 12.22");
    expect(titleFromPath("/Users/a/週會.wav")).toBe("週會");
    expect(fileName("Q4: 預算/人力?", "docx")).toBe("Q4_ 預算_人力_.docx");
  });
});

describe("what to record", () => {
  const sources = {
    microphones: [{ id: "m1", name: "內建麥克風" }, { id: "m2", name: "耳機" }],
    outputs: [{ id: "o1", name: "喇叭" }],
    apps: [{ id: "9", name: "Discord", playing: false }, { id: "10", name: "瀏覽器", playing: true }, { id: "11", name: "Microsoft Teams", playing: true }],
    microphone_access: "granted",
    output_access: "granted",
    app_access: "granted",
  } as const;
  it("starts with the meeting program that makes sound", () => {
    const plan = planCapture(sources, null);
    expect(plan.system).toMatchObject({ kind: "app", id: "11" });
    expect(plan.microphone).toBe("m1");
    expect(plan.choices.map((c) => c.id)).toEqual(["11", "9", "10", "o1"]);
  });
  it("takes the last choice again, by name, also when it was to leave one out", () => {
    expect(planCapture(sources, { microphone: "m2", system: { kind: "app", name: "瀏覽器" } })).toMatchObject({ microphone: "m2", system: { id: "10" } });
    expect(planCapture(sources, { microphone: null, system: null })).toMatchObject({ microphone: null, system: null });
    expect(planCapture(sources, { microphone: "gone", system: { kind: "app", name: "gone" } })).toMatchObject({ microphone: "m1", system: { id: "11" } });
  });
  it("offers only what the system can do or will ask about", () => {
    const plan = planCapture({ ...sources, microphone_access: "permission_refused", output_access: "permission_needed", app_access: "unsupported" }, null);
    expect(plan).toMatchObject({ microphones: [], microphone: null, system: { kind: "output", id: "o1" } });
    expect(plan.choices).toHaveLength(1);
    expect(canRecord({ ...sources, microphone_access: "unsupported", output_access: "unsupported", app_access: "unsupported" })).toBe(false);
  });
});

describe("what happens to the sound while recording", () => {
  const chosen = { mic: "耳機", system: null };
  const after = (...events: unknown[]) => events.reduce<typeof NO_SOUND>((s, e, i) => hear(s, readNotice(e, "capture_notice"), chosen, 100 + i), NO_SOUND);
  it("says nothing when the chosen device, or any device for the default, starts", () => {
    expect(after({ kind: "connected", track: "mic", name: "耳機" }).sources.mic).toEqual({ kind: "live", device: "耳機", told: null });
    expect(after({ kind: "connected", track: "system", name: "喇叭" }).sources.system).toEqual({ kind: "live", device: "喇叭", told: null });
  });
  it("tells about another device than the chosen one, a move, and a return", () => {
    expect(after({ kind: "connected", track: "mic", name: "內建" }).sources.mic).toMatchObject({ told: 100 });
    expect(after({ kind: "connected", track: "system", name: "喇叭" }, { kind: "connected", track: "system", name: "螢幕" }).sources.system).toMatchObject({ device: "螢幕", told: 101 });
    expect(after({ kind: "lost", track: "mic" }, { kind: "connected", track: "mic", name: "耳機" }).sources.mic).toMatchObject({ told: 101 });
  });
  it("keeps a lost source lost through a sleep, and leaves the other track alone", () => {
    const s = after({ kind: "connected", track: "system", name: "喇叭" }, { kind: "lost", track: "mic" }, { kind: "interrupted", ms: 9000 });
    expect(s).toEqual({ sources: { mic: { kind: "lost" }, system: { kind: "live", device: "喇叭", told: null } }, slept: { ms: 9000, told: 102 } });
  });
  it("refuses a notice it does not know", () => {
    expect(() => readNotice({ kind: "lost", track: "mix" }, "capture_notice")).toThrow("capture_notice.track");
  });
});

describe("one name corrected everywhere, and that taken back", () => {
  const t = { speakers: transcript.speakers, utterances: ["請冠羽看一下", "好", "冠羽說冠羽下午有空"].map((text, i) => ({ ...transcript.utterances[i]!, text })) };
  const term = (text: string, count: number) => ({ text, kind: "person", count, first: t.utterances[0]!.id });
  const m = { ...editSummary(minutes, "冠羽負責部署"), terms: [term("冠羽", 3), term("冠宇", 2)], decisions: [{ ...minutes.decisions[0]!, text: "先問冠羽" }] };
  const words = { transcript: t, minutes: m };
  const done = correct(words, { from: "冠羽", to: "冠宇" });

  it("changes every line and every text of the minutes, and counts them", () => {
    expect(done.lines.map((l) => [l.id, l.text, l.origin])).toEqual([
      ["u1", "請冠宇看一下", "user"],
      ["u3", "冠宇說冠宇下午有空", "user"],
    ]);
    expect(done.minutes).toMatchObject({ summary: "冠宇負責部署", decisions: [{ text: "先問冠宇", origin: "model" }], terms: [{ text: "冠宇", count: 5 }] });
    expect(done.changes.map((c) => c.at)).toEqual([0, 22000, null, null]);
  });
  it("keeps the summary word for word the same as the items it was put together from", () => {
    const note = (text: string) => ({ ...minutes.decisions[0]!, text });
    const task = { ...minutes.action_items[0]!, text: "把 API 交給冠羽", owner_text: "冠羽", due: "冠羽回來那天" };
    const made = {
      ...minutes,
      summary: "這場會議談了冠羽的交接。決議：部署改由冠羽負責；先問冠羽。還沒有結論：冠羽何時回來。",
      chapters: [{ ...minutes.chapters[0]!, title: "冠羽的交接", points: [note("冠羽下週請假")] }],
      decisions: [note("部署改由冠羽負責"), note("先問冠羽")],
      open_questions: [note("冠羽何時回來？")],
      proposals: [note("請冠羽先試一週")],
      action_items: [task],
      removed: { ...minutes.removed, action_items: [task], proposals: [note("冠羽兼任組長")] },
    };
    const right = correct({ transcript: t, minutes: made }, { from: "冠羽", to: "冠宇" });
    expect(right.minutes).toEqual(JSON.parse(JSON.stringify(made).replaceAll("冠羽", "冠宇")));
    expect(takeBack({ transcript: t, minutes: made }, right, { transcript: reword(t, right.lines), minutes: { ...right.minutes! } }).minutes).toEqual(made);
  });
  it("leaves minutes without the name alone", () => expect(correct({ transcript: t, minutes }, { from: "冠羽", to: "冠宇" }).minutes).toBeNull());
  it.each([
    ["雅婷和陳雅婷", "雅婷", "陳雅婷", "陳雅婷和陳雅婷"],
    ["陳雅婷和雅婷", "陳雅婷", "雅婷", "雅婷和雅婷"],
    ["RAPID 的 api 和API文件", "API", "Api", "RAPID 的 Api 和Api文件"],
    ["推到 github 和 GitHub", "github", "GitHub", "推到 GitHub 和 GitHub"],
    ["C++ 和 C", "C++", "C$&", "C$& 和 C"],
    ["沒有", "冠羽", "", "沒有"],
  ])("in %s, %s becomes %s", (text, from, to, wanted) => {
    const parts = marker({ from, to })(text);
    expect(parts.flatMap((p) => (p.kind === "old" ? [] : [p.text])).join("")).toBe(wanted);
    expect(parts.flatMap((p) => (p.kind === "new" ? [] : [p.text])).join("")).toBe(text);
  });
  it("goes back to exactly what was there", () => {
    const back = takeBack(words, done, { transcript: reword(t, done.lines), minutes: done.minutes });
    expect(reword(reword(t, done.lines), back.lines)).toEqual(t);
    expect(back.minutes).toEqual(m);
  });
  it("keeps what was changed after the correction", () => {
    const later = { transcript: editLine(reword(t, done.lines), t.utterances[0]!.id, { text: "請大家看一下" }), minutes: editItem(done.minutes!, minutes.action_items[0]!.id, { text: "寫好文件" }) };
    const back = takeBack(words, done, later);
    expect(reword(later.transcript, back.lines).utterances.map((u) => [u.text, u.origin])).toEqual([
      ["請大家看一下", "user"],
      ["好", "model"],
      ["冠羽說冠羽下午有空", "model"],
    ]);
    expect(back.minutes).toMatchObject({ summary: "冠羽負責部署", decisions: [{ text: "先問冠羽" }], action_items: [{ text: "寫好文件" }], terms: [{ text: "冠羽" }, { text: "冠宇" }] });
  });
});
