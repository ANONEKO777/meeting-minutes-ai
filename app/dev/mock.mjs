// A stand-in for the backend and the desktop shell, with made-up data. It needs no model, microphone or speaker.
//   node dev/mock.mjs [port]            routes of docs/SPEC.md section 3, and /dev/* for the window and the tests
//   POST /dev/control {"key": value}    changes a knob below, POST /dev/reset starts over
import { pipeline, Readable } from "node:stream";
import { randomUUID } from "node:crypto";
import { createServer } from "node:http";
import { pathToFileURL } from "node:url";
import { LIVE, NAMES_KEPT, minutesOf, transcriptOf } from "./data.mjs";

const TOKEN = "dev";
const RATE = 16000;
const HEADER = 44;
const STEPS = ["audio", "vad", "asr", "diarize", "merge", "minutes"];
const MIN = 60_000;

const KNOBS = {
  /** Length of one step of a job in ms. */
  stepMs: 1600,
  captionMs: 500,
  /** The step at which the next job fails, or null. */
  failAt: null,
  /** The backend does not answer. */
  down: false,
  liveFails: false,
  startCaptureFails: false,
  saveFails: false,
  empty: false,
  setup: "installed",
  microphone: "granted",
  output: "granted",
  app: "granted",
  /** The shell cannot start the backend. */
  noStart: false,
  silent: false,
  /** Steps whose model is not there. */
  skipped: [],
  /** The chosen microphone is unplugged, so another one is recorded. */
  microphoneGone: false,
  update: "available",
  /** What the model cannot read in the next minutes, as [start, end] in ms. */
  gaps: [],
  /** How many proposals the model writes down in the next minutes. */
  proposals: 3,
  /** Whether the speech model of this computer is told the names. */
  usesTerms: true,
};

/** One second of a quiet tone. It holds whole waves, so seconds can follow each other. */
const TONE = Buffer.alloc(RATE * 2);
for (let n = 0; n < RATE; n++) TONE.writeInt16LE(Math.round(500 * Math.sin((2 * Math.PI * 220 * n) / RATE)), n * 2);

const nothingYet = { transcript: null, minutes: null, job: null };

const OUT_OF_MEMORY = "記憶體不夠，辨識程式被停下來了。關掉用不到的程式後再試一次。";

function seed() {
  const now = Date.now();
  const meeting = (id, title, ageMin, duration_ms, state, source = "recorded") => ({
    id,
    title,
    created_at: new Date(now - ageMin * MIN).toISOString(),
    duration_ms,
    source,
    state,
    speaker_count: null,
    series_id: null,
    last_run: state === "done" ? { skipped: [], problem: null } : state === "failed" ? { skipped: [], problem: OUT_OF_MEMORY } : null,
  });
  const done = (m, lines, chapters) => {
    const transcript = transcriptOf(m.duration_ms, lines);
    return { meeting: m, transcript, minutes: minutesOf(transcript, m.duration_ms, chapters), job: null };
  };
  return new Map(
    [
      done(meeting("m-week", "產品週會", 90, 45 * MIN, "done"), 620, 6),
      { meeting: meeting("m-cut", "和供應商通話", 240, 12 * MIN, "recording"), ...nothingYet },
      { meeting: meeting("m-ready", "面試：前端工程師", 1500, 38 * MIN, "ready", "imported"), ...nothingYet },
      { meeting: meeting("m-failed", "客戶需求訪談", 1700, 64 * MIN, "failed", "imported"), ...nothingYet },
      done(meeting("m-long", "年度規劃工作坊（三小時）", 4400, 180 * MIN, "done", "imported"), 4000, 12),
    ].map((r) => [r.meeting.id, r]),
  );
}

/** What backend/core/edits.py does with the lengths and the words of a line. */
const cutMs = (start_ms, end_ms, before, after) => start_ms + Math.floor(((end_ms - start_ms) * [...before].length) / [...(before + after)].length);
function wholeText(a, b) {
  const halves = a.origin === "user" && b.origin === "user" && a.end_ms === b.start_ms && Math.abs(a.end_ms - cutMs(a.start_ms, b.end_ms, a.text, b.text)) <= 2;
  if (halves || /\s$/.test(a.text)) return a.text + b.text;
  return a.text.at(-1) <= "\x7f" && b.text[0] <= "\x7f" ? `${a.text} ${b.text}` : a.text + b.text;
}
const inOrder = (lines) => lines.sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms);
const notesOf = (minutes) => (minutes ? [...minutes.decisions, ...minutes.action_items, ...minutes.open_questions, ...minutes.proposals, ...minutes.chapters.flatMap((c) => c.points), ...Object.values(minutes.removed).flat()] : []);

/** What differs from the same list before is the person's, whatever the page says, as in backend/core/edits.py. */
function savedByPerson(now, old) {
  const points = (m) => m.chapters.flatMap((c) => c.points);
  const marked = (list, before) => {
    const was = new Map(before.map((n) => [n.id, JSON.stringify(n)]));
    return list.map((n) => (was.get(n.id) === JSON.stringify(n) ? n : { ...n, origin: "user" }));
  };
  const lists = ["decisions", "action_items", "open_questions", "proposals"];
  return {
    ...now,
    ...Object.fromEntries(lists.map((name) => [name, marked(now[name], [...old[name], ...old.removed[name]])])),
    chapters: now.chapters.map((c) => ({ ...c, points: marked(c.points, [...points(old), ...old.removed.points]) })),
  };
}

/** A new run: the person's items stay and the deleted ones stay away. This model writes the same items every time, so the ids tell them apart. */
function writtenAgain(fresh, old, gaps) {
  const { removed } = old;
  const turned = [...old.decisions, ...old.action_items, ...old.proposals].filter((n) => n.origin === "user");
  const merged = (list, was, removed) => {
    const mine = was.filter((n) => n.origin === "user");
    return [...mine, ...list.filter((n) => ![...mine, ...turned, ...removed].some((k) => k.id === n.id))];
  };
  return {
    ...fresh,
    ...(old.summary_origin === "user" ? { summary: old.summary, summary_origin: "user" } : {}),
    decisions: merged(fresh.decisions, old.decisions, removed.decisions),
    action_items: merged(fresh.action_items, old.action_items, removed.action_items),
    open_questions: merged(fresh.open_questions, old.open_questions, removed.open_questions),
    proposals: merged(fresh.proposals, old.proposals, removed.proposals),
    chapters: fresh.chapters.map((c, i) => ({ ...c, points: merged(c.points, old.chapters[i]?.points ?? [], removed.points) })),
    removed,
    gaps: gaps.map(([start_ms, end_ms]) => ({ start_ms, end_ms })),
  };
}

export function createMock() {
  let knobs, meetings, jobs, live, saved, levels, installed, download, recording, terms;
  const windows = new Set();
  const reset = () => {
    for (const job of jobs?.values() ?? []) job.cancel();
    for (const session of live?.values() ?? []) clearInterval(session.timer);
    knobs = { ...KNOBS };
    meetings = seed();
    jobs = new Map();
    live = new Map();
    saved = [];
    clearInterval(levels);
    levels = null;
    installed = false;
    download = null;
    recording = null;
    terms = NAMES_KEPT;
  };
  reset();

  class Refusal extends Error {
    constructor(status, code, message) {
      super(message);
      Object.assign(this, { status, code });
    }
  }
  const find = (id) => {
    const r = meetings.get(id);
    if (!r) throw new Refusal(404, "meeting_not_found", "找不到這場會議，可能已經刪除。");
    return r;
  };

  /** For a change that a running job would write over. */
  const idle = (id) => {
    const r = find(id);
    if (r.job) throw new Refusal(409, "meeting_busy", "這場會議正在處理中，請等它完成。");
    return r;
  };

  const sse = (res) => res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
  const say = (res, event, data) => res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);

  function startJob(names, { onDone, onFail, onCancel }) {
    const job = { id: randomUUID(), events: [], readers: new Set(), over: false };
    jobs.set(job.id, job);
    const emit = (event, data) => {
      job.events.push([event, data]);
      for (const res of job.readers) say(res, event, data);
    };
    const end = (event, data, then) => {
      clearInterval(timer);
      job.over = true;
      then?.();
      emit(event, data);
    };
    job.cancel = () => !job.over && end("cancelled", {}, onCancel);
    const failAt = knobs.failAt;
    knobs.failAt = null;
    const PARTS = 10;
    let at = 0;
    emit("status", { status: "queued" });
    const timer = setInterval(() => {
      if (knobs.down) return;
      const step = names[Math.floor(at / PARTS)];
      if (at === 0) emit("status", { status: "running" });
      if (step === undefined) return end("done", { skipped: knobs.skipped }, onDone);
      if (step === failAt && at % PARTS === 5) return end("failed", { error: { code: "out_of_memory", message: OUT_OF_MEMORY } }, onFail);
      emit("progress", { step, fraction: (at % PARTS) / PARTS, overall: at / (PARTS * names.length) });
      at++;
    }, knobs.stepMs / PARTS);
    return job;
  }

  function processMeeting(r, from) {
    if (r.job) throw new Refusal(409, "job_running", "這場會議正在整理中。");
    const settle = (state, last_run = r.meeting.last_run) => () => {
      r.meeting = { ...r.meeting, state, last_run };
      r.job = null;
    };
    const job = startJob(STEPS.slice(Math.max(0, STEPS.indexOf(from ?? "audio"))), {
      onDone: () => {
        r.transcript ??= transcriptOf(r.meeting.duration_ms, Math.max(8, Math.round(r.meeting.duration_ms / 4400)), r.meeting.id.length);
        if (!knobs.skipped.includes("minutes")) {
          const fresh = minutesOf(r.transcript, r.meeting.duration_ms, r.minutes?.chapters.length ?? 4, knobs.proposals);
          r.minutes = writtenAgain(fresh, r.minutes ?? fresh, knobs.gaps);
        }
        settle("done", { skipped: knobs.skipped, problem: null })();
      },
      onFail: settle("failed", { skipped: [], problem: OUT_OF_MEMORY }),
      onCancel: settle(r.transcript ? "done" : "ready"),
    });
    r.job = job.id;
    r.meeting = { ...r.meeting, state: "processing" };
    return { job_id: job.id };
  }

  function sound(req, res, r) {
    const size = HEADER + Math.floor((r.meeting.duration_ms / 1000) * RATE) * 2;
    const [, from = "0", to = ""] = /bytes=(\d+)-(\d*)/.exec(req.headers.range ?? "") ?? [];
    const start = Number(from);
    const end = Math.min(size - 1, to === "" ? size - 1 : Number(to));
    if (start >= size) return res.writeHead(416, { "content-range": `bytes */${size}` }).end();
    const header = Buffer.alloc(HEADER);
    header.write("RIFF", 0);
    header.writeUInt32LE(size - 8, 4);
    header.write("WAVEfmt ", 8);
    header.writeUInt32LE(16, 16);
    header.writeUInt16LE(1, 20);
    header.writeUInt16LE(1, 22);
    header.writeUInt32LE(RATE, 24);
    header.writeUInt32LE(RATE * 2, 28);
    header.writeUInt16LE(2, 32);
    header.writeUInt16LE(16, 34);
    header.write("data", 36);
    header.writeUInt32LE(size - HEADER, 40);
    const partial = req.headers.range !== undefined;
    res.writeHead(partial ? 206 : 200, {
      "content-type": "audio/wav",
      "accept-ranges": "bytes",
      "content-length": end - start + 1,
      ...(partial ? { "content-range": `bytes ${start}-${end}/${size}` } : {}),
    });
    // Sent piece by piece as the reader takes it, the way a server sends a file. Three hours are 345 MB.
    const pieces = function* () {
      let at = start;
      if (at < HEADER) {
        yield header.subarray(at, Math.min(HEADER, end + 1));
        at = HEADER;
      }
      while (at <= end) {
        const inTone = (at - HEADER) % TONE.length;
        const piece = TONE.subarray(inTone, inTone + end - at + 1);
        yield piece;
        at += piece.length;
      }
    };
    pipeline(Readable.from(pieces()), res, () => undefined);
  }

  function startLive(id) {
    if (knobs.liveFails) throw new Refusal(503, "live_model_missing", "還沒下載即時字幕的模型。");
    const session = live.get(id) ?? { sent: [], readers: new Set(), n: 0 };
    live.set(id, session);
    clearInterval(session.timer);
    session.timer = setInterval(() => {
      if (knobs.down) return;
      const line = Math.floor(session.n / 3);
      const part = session.n % 3;
      const [track, text] = LIVE[line % LIVE.length];
      const caption = { id: `l${line}`, track, start_ms: line * 3000, end_ms: line * 3000 + 900 * (part + 1), text: part === 2 ? text : text.slice(0, Math.ceil((text.length * (part + 1)) / 3)), final: part === 2 };
      session.n++;
      session.sent.push(caption);
      for (const res of session.readers) say(res, "caption", caption);
    }, knobs.captionMs);
  }

  const setup = () => ({
    hardware: { gpu_name: "NVIDIA GeForce RTX 4070", vram_bytes: 12282 * 2 ** 20, ram_bytes: 32 * 2 ** 30, disk_free_bytes: knobs.setup === "tight" ? 3e9 : 268e9 },
    profile: { id: "gpu", label: "顯示卡，標準", reason: "這張顯示卡放得下完整的模型，一小時的會議大約幾分鐘可以整理完。", warnings: knobs.setup === "slow" ? ["這台電腦沒有合用的顯示卡，整理的時間會比會議本身還長。"] : [], uses_terms: knobs.usesTerms },
    models: [
      ["asr", "Qwen3-ASR 1.7B", "把聲音寫成文字", 3.4e9, "Apache-2.0"],
      ["diar", "3D-Speaker CAM++", "分辨是誰在說話", 0.04e9, "Apache-2.0"],
      ["llm", "Qwen3.5 9B", "整理摘要、決議和待辦", 5.7e9, "Apache-2.0"],
    ].map(([id, name, purpose, size_bytes, license], i) => ({
      id,
      name,
      purpose,
      size_bytes,
      license,
      license_url: null,
      state: knobs.setup === "installed" || installed || i === 1 ? "installed" : "missing",
    })),
    active_download: jobs.get(download)?.over === false ? download : null,
    folder: "C:\\Users\\user\\AppData\\Local\\MeetingMinutes",
  });

  const routes = [
    ["GET", "/api/health", () => ({ ok: true, version: "0.1.0" })],
    ["GET", "/api/meetings", () => ({ meetings: knobs.empty ? [] : [...meetings.values()].map((r) => r.meeting).sort((a, b) => b.created_at.localeCompare(a.created_at)) })],
    [
      "POST",
      "/api/meetings/import",
      ({ body }) => {
        if (/壞掉|broken/.test(body.path)) throw new Refusal(400, "unreadable_audio", "這個檔案打不開，可能已經損壞，或不是聲音檔。");
        const meeting = { id: randomUUID(), title: body.title ?? "匯入的會議", created_at: new Date().toISOString(), duration_ms: 6 * MIN, source: "imported", state: "ready", speaker_count: body.speaker_count ?? null, series_id: null, last_run: null };
        meetings.set(meeting.id, { meeting, ...nothingYet });
        return meeting;
      },
    ],
    [
      "POST",
      "/api/meetings/record",
      ({ body }) => {
        const meeting = { id: randomUUID(), title: body.title ?? "會議錄音", created_at: new Date().toISOString(), duration_ms: 0, source: "recorded", state: "recording", speaker_count: null, series_id: null, last_run: null };
        meetings.set(meeting.id, { meeting, ...nothingYet });
        return { meeting, folder: `C:\\meetings\\${meeting.id}` };
      },
    ],
    [
      "POST",
      "/api/meetings/:id/recorded",
      ({ id }) => {
        const r = find(id);
        r.meeting = { ...r.meeting, state: "ready", duration_ms: r.meeting.duration_ms || 90_000 };
        return r.meeting;
      },
    ],
    [
      "GET",
      "/api/meetings/:id",
      ({ id }) => {
        const { meeting, transcript, minutes, job } = find(id);
        return { schema_version: 1, meeting, transcript, minutes, active_job: job };
      },
    ],
    ["PATCH", "/api/meetings/:id", ({ id, body }) => (find(id).meeting = { ...find(id).meeting, ...body })],
    ["DELETE", "/api/meetings/:id", ({ id }) => (find(id), meetings.delete(id), { ok: true })],
    ["POST", "/api/meetings/:id/process", ({ id, body }) => processMeeting(find(id), body.from_step)],
    [
      "PATCH",
      "/api/meetings/:id/speakers/:sub",
      ({ id, sub, body }) => {
        const speaker = find(id).transcript.speakers.find((s) => s.id === sub);
        if (body.name === "") throw new Refusal(422, "invalid_request", "要求的內容不正確：body/name。");
        speaker.name = body.name;
        return speaker;
      },
    ],
    [
      "POST",
      "/api/meetings/:id/speakers/merge",
      ({ id, body }) => {
        const r = find(id);
        r.transcript.speakers = r.transcript.speakers.filter((s) => s.id !== body.from);
        for (const u of r.transcript.utterances) if (u.speaker_id === body.from) u.speaker_id = body.into;
        for (const a of r.minutes ? [...r.minutes.action_items, ...r.minutes.removed.action_items] : []) if (a.owner === body.from) a.owner = body.into;
        return { ok: true };
      },
    ],
    [
      "PATCH",
      "/api/meetings/:id/utterances/:sub",
      ({ id, sub, body }) => {
        if (body.text?.includes("存不進去")) throw new Refusal(500, "disk_full", "磁碟滿了，修改沒有存進去。");
        const line = find(id).transcript.utterances.find((u) => u.id === sub);
        return Object.assign(line, body, { origin: "user" });
      },
    ],
    [
      "POST",
      "/api/meetings/:id/utterances/:sub/split",
      ({ id, sub, body: { at, new_id } }) => {
        const { transcript, minutes } = idle(id);
        const line = transcript.utterances.find((u) => u.id === sub);
        if (!line) throw new Refusal(404, "utterance_not_found", "找不到這句話。");
        if (transcript.utterances.some((u) => u.id === new_id)) return transcript;
        const after = [...line.text].slice(at).join("").trimStart();
        const before = line.text.slice(0, line.text.length - after.length);
        if (![before, after].every((half) => /[\p{L}\p{N}]/u.test(half))) throw new Refusal(422, "nothing_to_split", "切開的位置前後都要有字。請把游標移到另一個人開始說話的地方。");
        const cut_ms = cutMs(line.start_ms, line.end_ms, before, after);
        const second = { ...line, id: new_id, start_ms: cut_ms, text: after, origin: "user" };
        Object.assign(line, { end_ms: cut_ms, text: before, origin: "user" });
        transcript.utterances.push(second);
        inOrder(transcript.utterances);
        for (const n of notesOf(minutes)) n.evidence = n.evidence.flatMap((e) => (e === sub ? [sub, new_id] : [e]));
        return transcript;
      },
    ],
    [
      "POST",
      "/api/meetings/:id/utterances/:sub/join",
      ({ id, sub, body: { next_id } }) => {
        const { transcript, minutes } = idle(id);
        const lines = transcript.utterances;
        const i = lines.findIndex((u) => u.id === sub);
        const line = lines[i];
        if (!line) throw new Refusal(404, "utterance_not_found", "找不到這句話。");
        if (!lines.some((u) => u.id === next_id)) return transcript;
        const next = lines.slice(i + 1).find((u) => u.track === line.track);
        if (next?.id !== next_id) throw new Refusal(409, "not_next_line", "這兩句不是前後相連的句子，不能合併。請重新打開這場會議再試一次。");
        Object.assign(line, { text: wholeText(line, next), end_ms: Math.max(line.end_ms, next.end_ms), origin: "user" });
        lines.splice(lines.indexOf(next), 1);
        inOrder(lines);
        for (const n of notesOf(minutes)) n.evidence = [...new Set(n.evidence.map((e) => (e === next_id ? sub : e)))];
        for (const t of minutes?.terms ?? []) if (t.first === next_id) t.first = sub;
        return transcript;
      },
    ],
    ["PUT", "/api/meetings/:id/minutes", ({ id, body }) => (find(id).minutes = savedByPerson(body, find(id).minutes))],
    [
      "PUT",
      "/api/meetings/:id/wording",
      ({ id, body }) => {
        const r = idle(id);
        const known = new Map(r.transcript.utterances.map((u) => [u.id, u]));
        if (body.lines.some((l) => !known.has(l.id))) throw new Refusal(404, "utterance_not_found", "找不到這句話。");
        for (const { id: line, text, origin } of body.lines) Object.assign(known.get(line), { text, origin });
        if (body.minutes) r.minutes = body.minutes;
        return r.transcript;
      },
    ],
    ["GET", "/api/terms", () => ({ terms })],
    ["PUT", "/api/terms", ({ body }) => ({ terms: (terms = tidy(body.terms)) })],
    ["GET", "/api/setup", setup],
    [
      "POST",
      "/api/setup/downloads",
      ({ body }) => ({ job_id: (download = startJob(body.ids, { onDone: () => (installed = true) }).id) }),
    ],
    ["POST", "/api/jobs/:id/cancel", ({ id }) => (jobs.get(id)?.cancel(), { ok: true })],
    ["POST", "/api/live/:id/start", ({ id }) => (startLive(id), { ok: true })],
    ["POST", "/api/live/:id/stop", ({ id }) => (clearInterval(live.get(id)?.timer), { ok: true })],
  ];

  const commands = {
    backend_info: ({ port }) => {
      if (knobs.noStart) throw { code: "backend.missing", message: "找不到背景服務的檔案，可能被防毒軟體移走了。請重新安裝這個 App。" };
      return knobs.down ? null : { port, token: TOKEN };
    },
    pick_audio_file: () => "C:\\錄音\\行銷會議 12-22.m4a",
    save_file_as: ({ args }) => {
      if (knobs.saveFails) throw "檔案存不進去，可能正被另一個程式開啟。";
      saved.push({ name: args.suggested_name, bytes: args.bytes });
      return `C:\\匯出\\${args.suggested_name}`;
    },
    list_capture_sources: () => ({
      microphones: [
        { id: "mic-1", name: "耳機麥克風（USB）" },
        { id: "mic-2", name: "內建麥克風陣列" },
      ],
      outputs: [{ id: "out-1", name: "喇叭（Realtek Audio）" }],
      apps: [
        { id: "app-1", name: "Google Chrome", playing: false },
        { id: "app-2", name: "Microsoft Teams", playing: true },
        { id: "app-3", name: "Discord", playing: false },
      ],
      microphone_access: knobs.microphone,
      output_access: knobs.output,
      app_access: knobs.app,
    }),
    start_capture: ({ args }) => {
      if (knobs.startCaptureFails) throw { code: "device_busy", message: "麥克風正被另一個程式獨占使用。請關掉那個程式，或換一支麥克風。" };
      const known = commands.list_capture_sources();
      const nameOf = (list, id) => list.find((x) => x.id === id)?.name;
      const tell = (track, name) => {
        for (const res of windows) say(res, "capture_notice", { kind: "connected", track, name });
      };
      if (args.microphone !== null) tell("mic", knobs.microphoneGone ? "內建麥克風陣列" : nameOf(known.microphones, args.microphone));
      if (args.system) tell("system", nameOf(args.system.kind === "app" ? known.apps : known.outputs, args.system.id));
      let n = 0;
      recording = { folder: args.folder, began: Date.now(), microphone: args.microphone !== null, system: args.system !== null };
      levels = setInterval(() => {
        n++;
        const wave = (k) => (knobs.silent ? 0 : Math.max(0, Math.sin(n / k)) ** 2 * 0.3);
        for (const res of windows) say(res, "capture_levels", { mic: wave(7), system: wave(11) });
      }, 100);
      return null;
    },
    capture_status: () => recording && { folder: recording.folder, elapsed_ms: Date.now() - recording.began, microphone: recording.microphone, system: recording.system },
    stop_capture: () => (clearInterval(levels), (recording = null), { duration_ms: 90_000, dropped_ms: 0, problem: null }),
    open_data_folder: () => null,
    update_check: () => {
      if (knobs.update === "failed") throw "連不到更新伺服器。請檢查網路後再試一次。";
      return knobs.update === "available" ? { state: "available", current: "0.1.0", version: "0.2.0", notes: "即時字幕更快出現。\n修正匯出 Word 時的表格寬度。" } : { state: "upToDate", current: "0.1.0" };
    },
    update_install: () => new Promise((resolve) => setTimeout(() => resolve(null), 800)),
  };

  /** The part of backend/core/terms.py that shows in the page. */
  function tidy(written) {
    const names = written.flatMap((t) => t.split(/[\r\n\t,，、;；|]+/)).map((t) => t.trim()).filter(Boolean);
    const short = names.find((n) => [...n].length < 2);
    if (short) throw new Refusal(422, "term_too_short", `「${short}」只有一個字，請寫完整的名稱。`);
    return [...new Set(names)];
  }

  const readBody = async (req) => {
    const parts = [];
    for await (const p of req) parts.push(p);
    return parts.length > 0 ? JSON.parse(Buffer.concat(parts).toString("utf8")) : {};
  };

  const server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://127.0.0.1");
    const path = url.pathname;
    res.setHeader("access-control-allow-origin", req.headers.origin ?? "*");
    res.setHeader("access-control-allow-headers", "authorization, content-type");
    res.setHeader("access-control-allow-methods", "GET, POST, PUT, PATCH, DELETE");
    if (req.method === "OPTIONS") return res.writeHead(204).end();
    const json = (status, value) => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
    try {
      if (path === "/dev/control") return json(200, Object.assign(knobs, await readBody(req)));
      if (path === "/dev/reset") return reset(), json(200, {});
      if (path === "/dev/saved") return json(200, saved);
      if (path === "/dev/terms") return json(200, terms);
      if (path === "/dev/meetings") return json(200, Object.fromEntries(meetings));
      if (path === "/dev/capture-notice") {
        const notice = await readBody(req);
        for (const w of windows) say(w, "capture_notice", notice);
        return json(200, {});
      }
      if (path === "/dev/capture-failed") {
        clearInterval(levels);
        for (const w of windows) say(w, "capture_failed", { code: "capture_disk_full", message: "磁碟空間不足，錄音已停止，先前的內容已保留。" });
        return json(200, {});
      }
      if (path === "/dev/events") {
        sse(res);
        windows.add(res);
        return res.on("close", () => windows.delete(res));
      }
      if (path.startsWith("/dev/invoke/")) {
        const command = commands[path.slice("/dev/invoke/".length)];
        if (!command) return json(200, { error: `沒有這個指令：${path}` });
        try {
          return json(200, { value: await command({ args: await readBody(req), port: req.socket.localPort }) });
        } catch (error) {
          return json(200, { error });
        }
      }

      if (knobs.down) return req.socket.destroy();
      if (req.headers.authorization !== `Bearer ${TOKEN}` && url.searchParams.get("token") !== TOKEN) throw new Refusal(401, "unauthorized", "沒有權限。");

      const [, kind, id, what] = /^\/api\/(jobs|live|meetings)\/([^/]+)\/(events|audio|export)$/.exec(path) ?? [];
      if (what === "events") {
        const from = kind === "jobs" ? jobs.get(id) : (live.get(id) ?? live.set(id, { sent: [], readers: new Set(), n: 0 }).get(id));
        if (!from) throw new Refusal(404, "job_not_found", "找不到這個工作。");
        sse(res);
        for (const [event, data] of from.events ?? from.sent.map((c) => ["caption", c])) say(res, event, data);
        from.readers.add(res);
        return res.on("close", () => from.readers.delete(res));
      }
      if (what === "audio") return sound(req, res, find(id));
      if (what === "export") {
        const format = url.searchParams.get("format");
        return res.writeHead(200, { "content-type": "application/octet-stream" }).end(`# ${find(id).meeting.title}\n\n匯出格式：${format}\n`);
      }
      for (const [method, pattern, run] of routes) {
        const match = new RegExp(`^${pattern.replace(/:(\w+)/g, "(?<$1>[^/]+)")}$`).exec(path);
        if (method === req.method && match) return json(200, run({ ...match.groups, body: await readBody(req) }));
      }
      throw new Refusal(404, "not_found", "沒有這個功能。");
    } catch (e) {
      if (e instanceof Refusal) return json(e.status, { error: { code: e.code, message: e.message } });
      console.error(e);
      json(500, { error: { code: "internal", message: "模擬後端出錯了。" } });
    }
  });
  server.on("close", reset);
  return server;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const port = Number(process.argv[2] ?? 8799);
  createMock().listen(port, "127.0.0.1", () => console.log(`mock on http://127.0.0.1:${port}`));
}
