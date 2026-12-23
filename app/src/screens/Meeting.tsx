import { type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BookOpenText, Download, MoreHorizontal, RefreshCw, Users } from "lucide-react";
import { messageOf } from "../api/client";
import { saveFileAs, stopCapture } from "../api/shell";
import { type ExportFormat, type MeetingDetail, type MeetingId, type Minutes, STEPS, type Step, type Transcript } from "../api/types";
import { type Correction, type Rewording, correct, reword, takeBack } from "../logic/correct";
import { fileName, span, when } from "../logic/format";
import { type JobState, STEP_NAMES, ended, stepOf } from "../logic/job";
import { go, useApp } from "../state/app";
import { useStorePart } from "../state/store";
import { Captions } from "../ui/Captions";
import { type Loaded } from "../ui/hooks";
import { Button, Dialog, Editable, Empty, IconButton, Notice, Progress, Top, copyText, cx, openMenu } from "../ui/kit";
import { CorrectDialog } from "./Correct";
import { PeopleField } from "./Home";
import { MindMapTab } from "./MindMap";
import { MinutesTab } from "./Minutes";
import { useNames } from "./Names";
import { PlayerBar } from "./PlayerBar";
import { StatsTab } from "./Stats";
import { TranscriptTab } from "./Transcript";

const TABS = [
  ["transcript", "逐字稿"],
  ["minutes", "會議紀錄"],
  ["map", "心智圖"],
  ["stats", "發言統計"],
] as const;
type Tab = (typeof TABS)[number][0];

const EXPORTS: readonly (readonly [ExportFormat, string])[] = [
  ["docx", "會議紀錄（Word）"],
  ["md", "會議紀錄（Markdown）"],
  ["srt", "字幕（SRT）"],
  ["vtt", "字幕（VTT）"],
  ["mindmap.md", "心智圖大綱（Markdown）"],
];

/** What the tabs get. A change shows at once and is sent after the ones before it. */
export interface Editing {
  readonly locked: boolean;
  readonly transcript: (change: (t: Transcript) => Transcript, send: () => Promise<void>, alsoMinutes?: (m: Minutes) => Minutes) => void;
  readonly minutes: (change: (m: Minutes) => Minutes) => void;
  /** Takes a change back. What was the model's is the model's again, so the next run may write it anew. */
  readonly undoMinutes: (change: (m: Minutes) => Minutes) => void;
  /** Asks for the right spelling of `name`, then changes it everywhere in the meeting. */
  readonly correct: (name: string) => void;
}

export function MeetingScreen({ id }: { readonly id: MeetingId }) {
  const { api, tick, jobs } = useApp();
  const [detail, setDetail] = useState<Loaded<MeetingDetail>>({ kind: "loading" });
  const load = useCallback(async () => {
    try {
      const value = await api.meeting(id);
      setDetail({ kind: "loaded", value });
      if (value.active_job) jobs.follow(api, id, value.active_job);
    } catch (error) {
      setDetail((now) => (now.kind === "loaded" ? now : { kind: "failed", error }));
    }
  }, [api, id, jobs]);
  useEffect(() => void load(), [load, tick]);

  const home = () => go({ kind: "home" });
  if (detail.kind === "loaded") return <Opened detail={detail.value} setDetail={(value) => setDetail({ kind: "loaded", value })} reload={load} />;
  return (
    <>
      <Top title={null} back={home} />
      {detail.kind === "loading" ? (
        <p className="quiet pad">正在打開會議…</p>
      ) : (
        <Empty title="打不開這場會議">
          <p>{messageOf(detail.error)}</p>
          <Button onClick={() => void load()}>再試一次</Button>
        </Empty>
      )}
    </>
  );
}

function Opened({ detail, setDetail, reload }: { readonly detail: MeetingDetail; readonly setDetail: (d: MeetingDetail) => void; readonly reload: () => Promise<void> }) {
  const { api, online, jobs, player, recorder, names, fail, toast } = useApp();
  const { list, told } = useNames();
  const { meeting, transcript, minutes } = detail;
  const { id, last_run } = meeting;
  const job = useStorePart(jobs.states, (s) => s[id]);
  const [tab, setTab] = useState<Tab>("transcript");
  const [query, setQuery] = useState("");
  const [again, setAgain] = useState(false);
  const [listening, setListening] = useState(false);
  const [correcting, setCorrecting] = useState<string | null>(null);
  const running = meeting.state === "processing" || (job !== undefined && !ended(job));
  const locked = running || !online;

  const audioReady = meeting.state === "done" || meeting.state === "failed" || transcript !== null || (job?.kind === "running" && stepOf(job.step) !== "audio");
  useEffect(() => player.open(audioReady ? api.audioUrl(id) : null, meeting.duration_ms), [player, api, id, audioReady, meeting.duration_ms]);
  useEffect(() => () => player.pause(), [player]);

  const latest = useRef(detail);
  latest.current = detail;
  const queue = useRef(Promise.resolve());
  const change = useCallback(
    (part: Partial<MeetingDetail>, send: () => Promise<void>) => {
      const before = latest.current;
      latest.current = { ...before, ...part };
      setDetail(latest.current);
      queue.current = queue.current.then(send).catch(async (e: unknown) => {
        fail(e);
        setDetail(before);
        await reload();
      });
    },
    [fail, reload, setDetail],
  );
  const write = useCallback(
    (words: Rewording) => {
      const { transcript: t } = latest.current;
      if (t) change({ transcript: reword(t, words.lines), ...(words.minutes ? { minutes: words.minutes } : {}) }, () => api.reword(id, words));
    },
    [change, api, id],
  );
  const editing = useMemo(
    (): Editing => ({
      locked,
      transcript: (edit, send, alsoMinutes) => {
        const { transcript: t, minutes: m } = latest.current;
        if (t) change({ transcript: edit(t), ...(m && alsoMinutes ? { minutes: alsoMinutes(m) } : {}) }, send);
      },
      minutes: (edit) => {
        const { minutes: m } = latest.current;
        if (!m) return;
        const next = edit(m);
        change({ minutes: next }, () => api.saveMinutes(id, next));
      },
      undoMinutes: (edit) => {
        const { minutes: m } = latest.current;
        if (m) write({ lines: [], minutes: edit(m) });
      },
      correct: setCorrecting,
    }),
    [locked, change, write, api, id],
  );

  const correctAll = (correction: Correction, added: boolean) => {
    setCorrecting(null);
    const { transcript: t, minutes: m } = latest.current;
    if (!t) return;
    const before = { transcript: t, minutes: m };
    const done = correct(before, correction);
    write(done);
    // The search goes with the name, so that the corrected lines are the ones that show.
    setQuery((q) => (q.trim() === correction.from ? correction.to : q));
    const undo = () => {
      const { transcript: now, minutes } = latest.current;
      if (now) write(takeBack(before, done, { transcript: now, minutes }));
      if (added) void names.remove(correction.to).catch(fail);
    };
    toast({ text: `已把「${correction.from}」都改成「${correction.to}」${added ? "，也加進詞彙表" : ""}。`, tone: "note", stays: true, action: { label: "復原", run: undo } });
  };

  const run = async (from?: Step) => {
    try {
      jobs.follow(api, id, await api.process(id, from));
      await reload();
    } catch (e) {
      fail(e);
    }
  };
  const finishRecording = async () => {
    if (meeting.state !== "recording") return;
    // The page may have been loaded again while the shell still records.
    await stopCapture().catch(() => undefined);
    await api.recorded(id);
  };
  const save = async (format: ExportFormat) => {
    try {
      if (await saveFileAs(fileName(meeting.title, format), await api.exportAs(id, format))) toast({ text: "已經匯出。", tone: "note" });
    } catch (e) {
      fail(e);
    }
  };
  const copy = async () => {
    try {
      await copyText(new TextDecoder().decode(await api.exportAs(id, "md")));
      toast({ text: "已複製會議紀錄。", tone: "note" });
    } catch (e) {
      fail(e);
    }
  };
  const openTranscript = useCallback((search: string) => {
    setQuery(search);
    setTab("transcript");
  }, []);

  const readAt = (ms: number) => {
    // At 0 the player counts as not started, and the transcript would not go to its first line.
    player.seek(Math.max(1, ms));
    openTranscript("");
  };
  const showTranscript = useCallback(() => setTab("transcript"), []);
  const onTabKey = (e: KeyboardEvent) => {
    const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    const next = TABS[(TABS.findIndex(([t]) => t === tab) + step + TABS.length) % TABS.length];
    if (!next) return;
    setTab(next[0]);
    document.getElementById(`tab-${next[0]}`)?.focus();
  };

  const captions = recorder.captions.get();
  const captured = captions.meeting === id ? captions.list : [];
  return (
    <>
      <Top
        back={() => go({ kind: "home" })}
        title={
          <>
            <h1>
              <Editable
                label="會議名稱"
                value={meeting.title}
                locked={!online}
                onSave={(title) => title !== "" && change({ meeting: { ...meeting, title } }, () => api.change(id, { title }))}
              />
            </h1>
            <span className="quiet">
              {when(meeting.created_at)}・{span(meeting.duration_ms)}
              {transcript && `・${transcript.speakers.length} 人`}
            </span>
          </>
        }
      >
        <Button
          disabled={!transcript || !online}
          data-testid="export"
          onClick={(e) =>
            openMenu(e.currentTarget, "匯出", [
              { label: "複製會議紀錄", run: () => void copy(), disabled: !minutes },
              "line",
              ...EXPORTS.map(([format, label]) => ({ label, run: () => void save(format), disabled: !minutes && format !== "srt" && format !== "vtt" })),
            ])
          }
        >
          <Download size={16} />
          匯出
        </Button>
        <IconButton
          label="其他動作"
          disabled={locked || !transcript}
          data-testid="more"
          onClick={(e) =>
            openMenu(e.currentTarget, "其他動作", [
              { label: "重新整理會議紀錄", icon: <RefreshCw size={15} />, run: () => void run("minutes") },
              { label: "重新分辨說話者…", icon: <Users size={15} />, run: () => setAgain(true) },
              ...(told && list !== null && list.length > 0 ? [{ label: "用詞彙表重新辨識…", icon: <BookOpenText size={15} />, run: () => setListening(true) }] : []),
            ])
          }
        >
          <MoreHorizontal size={18} />
        </IconButton>
      </Top>

      {running && transcript && <Rerun job={job} />}
      {!running && meeting.state === "done" && last_run && last_run.skipped.length > 0 && <Skipped steps={last_run.skipped} />}
      {!running && meeting.state === "failed" && transcript && <Failed problem={last_run?.problem} onAgain={() => void run()} online={online} />}

      {transcript ? (
        <>
          <div className="tabs" role="tablist" aria-label="會議內容" onKeyDown={onTabKey}>
            {TABS.map(([t, name]) => (
              <button key={t} id={`tab-${t}`} type="button" role="tab" aria-selected={tab === t} aria-controls="panel" tabIndex={tab === t ? 0 : -1} onClick={() => setTab(t)}>
                {name}
              </button>
            ))}
          </div>
          <div className="panel" id="panel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
            <div className="kept" hidden={tab !== "transcript"}>
              <TranscriptTab id={id} transcript={transcript} minutes={minutes} editing={editing} query={query} onQuery={setQuery} visible={tab === "transcript"} onShow={showTranscript} />
            </div>
            {tab === "stats" && <StatsTab transcript={transcript} duration_ms={meeting.duration_ms} />}
            {tab === "minutes" &&
              (minutes ? <MinutesTab minutes={minutes} transcript={transcript} editing={editing} onSearch={openTranscript} onRead={readAt} onRun={() => void run("minutes")} /> : <NoMinutes running={running} onRun={() => void run("minutes")} />)}
            {tab === "map" && (minutes ? <MindMapTab detail={detail} /> : <NoMinutes running={running} onRun={() => void run("minutes")} />)}
          </div>
        </>
      ) : (
        <main className="processing">
          {running ? (
            <Processing job={job} onCancel={() => detail.active_job && void api.cancelJob(detail.active_job).catch(fail)} />
          ) : meeting.state === "failed" ? (
            <Failed problem={last_run?.problem} onAgain={() => void run()} online={online} />
          ) : (
            <Empty title={meeting.state === "recording" ? "這段錄音中斷過" : "這場會議還沒整理"}>
              <p>{meeting.state === "recording" ? "已經錄下來的聲音都還在，可以直接整理。" : "整理之後會有逐字稿和會議紀錄。"}</p>
              <Button look="main" disabled={!online} onClick={() => void finishRecording().then(() => run(), fail)}>
                開始整理
              </Button>
            </Empty>
          )}
          {captured.length > 0 && (
            <section className="kept-captions">
              <h2>開會時的字幕</h2>
              <p className="quiet">
                這是即時字幕，還沒分出每個人。整理完會換成正式的逐字稿。{audioReady ? "按一句就能聽。" : "聲音準備好之後，按一句就能聽。"}
              </p>
              <Captions list={captured} {...(audioReady ? { onJump: (ms: number) => player.play(ms) } : {})} />
            </section>
          )}
        </main>
      )}
      <PlayerBar transcript={transcript} minutes={minutes} onShow={showTranscript} showing={tab === "transcript"} />

      {correcting !== null && transcript && <CorrectDialog from={correcting} words={{ transcript, minutes }} onClose={() => setCorrecting(null)} onCorrect={correctAll} />}
      {listening && (
        <Dialog
          title="用詞彙表重新辨識"
          onClose={() => setListening(false)}
          footer={
            <>
              <Button onClick={() => setListening(false)}>取消</Button>
              <Button
                look="main"
                type="submit"
                data-testid="confirm-listen"
                onClick={() => {
                  setListening(false);
                  void run();
                }}
              >
                重新辨識
              </Button>
            </>
          }
        >
          <p>會用現在的詞彙表重新聽一次整場錄音，再重新整理會議紀錄。可能要花和第一次整理差不多的時間。</p>
          <p>你改過的句子、決議和待辦都會留著。</p>
        </Dialog>
      )}
      {again && (
        <AgainDialog
          count={meeting.speaker_count}
          onClose={() => setAgain(false)}
          onStart={(speaker_count) => {
            setAgain(false);
            void api.change(id, { speaker_count }).then(() => run("diarize"), fail);
          }}
        />
      )}
    </>
  );
}

function NoMinutes({ running, onRun }: { readonly running: boolean; readonly onRun: () => void }) {
  return (
    <Empty title={running ? "正在整理會議紀錄" : "還沒有會議紀錄"}>
      <p>{running ? "整理好就會出現在這裡，現在可以先看逐字稿。" : "逐字稿已經有了，可以從逐字稿整理出摘要、決議和待辦。"}</p>
      {!running && (
        <Button look="main" onClick={onRun}>
          整理會議紀錄
        </Button>
      )}
    </Empty>
  );
}

function Rerun({ job }: { readonly job: JobState | undefined }) {
  const step = job?.kind === "running" ? stepOf(job.step) : null;
  return (
    <div className="rerun" role="status">
      <span>
        {step ? `正在${STEP_NAMES[step]}` : job?.kind === "running" ? "準備開始" : "正在排隊"}，完成前不能修改。
      </span>
      <Progress value={job?.kind === "running" ? job.overall : 0} label="整理進度" />
    </div>
  );
}

function Skipped({ steps }: { readonly steps: readonly Step[] }) {
  const names = steps.map((s) => `「${STEP_NAMES[s]}」`);
  return (
    <Notice tone="warn" action={<Button onClick={() => go({ kind: "settings" })}>看缺少的模型</Button>}>
      <strong>有些步驟沒有做：{names.join("、")}。</strong>
      需要的模型還沒下載。下載後再整理一次就會補上。
    </Notice>
  );
}

function Failed({ problem, onAgain, online }: { readonly problem: string | null | undefined; readonly onAgain: () => void; readonly online: boolean }) {
  return (
    <Notice
      tone="bad"
      action={
        <Button onClick={onAgain} disabled={!online} data-testid="again">
          從中斷的地方繼續
        </Button>
      }
    >
      <strong>這場會議沒有整理完。</strong>
      {problem ?? "錄音還在，已經做完的部分也會留著。"}
    </Notice>
  );
}

function Processing({ job, onCancel }: { readonly job: JobState | undefined; readonly onCancel: () => void }) {
  const now = job?.kind === "running" ? stepOf(job.step) : null;
  const at = now ? STEPS.indexOf(now) : -1;
  return (
    <section className="steps" aria-label="整理進度">
      <header>
        <h2>{job?.kind !== "running" ? "排隊中，前一個工作完成就開始" : now === null ? "準備開始" : `已完成 ${Math.floor((job?.kind === "running" ? job.overall : 0) * 100)}%`}</h2>
        <Button look="quiet" onClick={onCancel} data-testid="cancel-job">
          停止整理
        </Button>
      </header>
      <Progress value={job?.kind === "running" ? job.overall : 0} label="全部進度" />
      <ol>
        {STEPS.map((s, i) => (
          <li key={s} className={cx(i < at && "past", i === at && "now")} aria-current={i === at ? "step" : undefined}>
            <span>{STEP_NAMES[s]}</span>
            <span className="quiet">{i < at ? "完成" : i === at && job?.kind === "running" ? `${Math.floor(job.fraction * 100)}%` : ""}</span>
          </li>
        ))}
      </ol>
      <p className="quiet">可以先去做別的事，整理會在背景繼續。</p>
    </section>
  );
}

function AgainDialog({ count, onClose, onStart }: { readonly count: number | null; readonly onClose: () => void; readonly onStart: (count: number | null) => void }) {
  const [people, setPeople] = useState(count);
  return (
    <Dialog
      title="重新分辨說話者"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button look="main" type="submit" onClick={() => onStart(people)}>
            重新分辨
          </Button>
        </>
      }
    >
      <p>會依新的人數重新標示誰在說話，再重新整理會議紀錄。說話者的名稱可能要再改一次。</p>
      <PeopleField value={people} onChange={setPeople} />
    </Dialog>
  );
}
