import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, Copy, RefreshCw, Square } from "lucide-react";
import { OS, PERMISSION_STEPS } from "../api/platform";
import { type Access, type CaptureSources, DEFAULT_DEVICE, type Levels, listCaptureSources, onLevels } from "../api/shell";
import { clock, span } from "../logic/format";
import { type Choice, type Remembered, canRecord, planCapture } from "../logic/sources";
import type { Source } from "../logic/sound";
import { go, useApp } from "../state/app";
import type { Recording } from "../state/recorder";
import { useStore } from "../state/store";
import { Captions } from "../ui/Captions";
import { Button, Empty, Notice, Top, composing, copyText } from "../ui/kit";
import { type Loaded, useNow, useStickToEnd } from "../ui/hooks";
import { messageOf } from "../api/client";

const REMEMBERED = "minutes.capture";
const ANNOUNCEMENT = "提醒大家：這場會議會錄音，用來整理會議紀錄。錄音只留在我的電腦，不會上傳。";

function remembered(): Remembered | null {
  try {
    return JSON.parse(window.localStorage.getItem(REMEMBERED) ?? "null") as Remembered | null;
  } catch {
    return null;
  }
}

export function RecordScreen() {
  const { recorder } = useApp();
  const state = useStore(recorder.state);
  return state.kind === "recording" || state.kind === "stopping" ? <Running state={state} /> : <Prepare busy={state.kind === "starting"} />;
}

const same = (a: Choice | null, b: Choice | null) => a?.kind === b?.kind && a?.id === b?.id;

function Prepare({ busy }: { readonly busy: boolean }) {
  const { recorder, online } = useApp();
  const [sources, setSources] = useState<Loaded<CaptureSources>>({ kind: "loading" });
  const [title, setTitle] = useState("");
  const [microphone, setMicrophone] = useState<string | null>(null);
  const [system, setSystem] = useState<Choice | null>(null);
  const [problem, setProblem] = useState("");

  const load = useCallback(async () => {
    try {
      const value = await listCaptureSources();
      const plan = planCapture(value, remembered());
      setMicrophone(plan.microphone);
      setSystem(plan.system);
      setSources({ kind: "loaded", value });
    } catch (error) {
      setSources({ kind: "failed", error });
    }
  }, []);
  useEffect(() => void load(), [load]);

  const top = <Top title={<h1>開始錄音</h1>} back={() => go({ kind: "home" })} />;
  if (sources.kind === "loading") {
    return (
      <>
        {top}
        <p className="quiet pad">正在找麥克風和聲音來源…</p>
      </>
    );
  }
  if (sources.kind === "failed" || !canRecord(sources.value)) {
    const unsupported = sources.kind === "loaded";
    return (
      <>
        {top}
        <Empty title={unsupported ? "這台電腦不支援錄音" : "找不到可以錄的聲音"}>
          <p>
            {unsupported
              ? "這個系統版本沒有提供錄音的方法。可以用手機或會議軟體錄音，再把檔案匯入，一樣能整理成逐字稿和會議紀錄。"
              : messageOf(sources.error)}
          </p>
          {unsupported ? <Button onClick={() => go({ kind: "home" })}>回去匯入錄音檔</Button> : <Button onClick={() => void load()}>再找一次</Button>}
        </Empty>
      </>
    );
  }

  const access = sources.value;
  const plan = planCapture(sources.value, null);
  const apps = plan.choices.filter((c) => c.kind === "app");
  const outputs = plan.choices.filter((c) => c.kind === "output");
  const playing = new Set(access.apps.filter((a) => a.playing).map((a) => a.id));
  const nothing = microphone === null && system === null;
  const start = async () => {
    setProblem("");
    window.localStorage.setItem(REMEMBERED, JSON.stringify({ microphone, system: system && { kind: system.kind, name: system.name } } satisfies Remembered));
    try {
      const mic = plan.microphones.find((m) => m.id === microphone);
      const chosen = { mic: mic && mic.id !== DEFAULT_DEVICE ? mic.name : null, system: system && system.id !== DEFAULT_DEVICE ? system.name : null };
      await recorder.start({ microphone, system: system && { kind: system.kind, id: system.id } }, chosen, title.trim() || null);
    } catch (e) {
      setProblem(messageOf(e));
      void load();
    }
  };
  const choice = (value: Choice | null, name: string, note?: string) => (
    <label className="choice" key={value ? `${value.kind}-${value.id}` : "none"}>
      <input type="radio" name="system" checked={same(system, value)} onChange={() => setSystem(value)} />
      <span>{name}</span>
      {note && <small>{note}</small>}
    </label>
  );
  return (
    <>
      {top}
      <main className="prepare">
        <div className="prepare-form">
          {problem !== "" && (
            <Notice tone="bad">
              <strong>沒有開始錄音。</strong>
              {problem}
            </Notice>
          )}
          <PermissionNotices access={access} onAgain={() => void load()} />
          <label className="field">
            會議名稱
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="可以不填，之後再改" onKeyDown={(e) => e.key === "Enter" && !composing(e) && !nothing && void start()} />
          </label>
          <label className="field">
            你的聲音
            <select value={microphone ?? ""} onChange={(e) => setMicrophone(e.target.value || null)} disabled={plan.microphones.length === 0} data-testid="microphone">
              {plan.microphones.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
              <option value="">{plan.microphones.length === 0 ? "沒有可用的麥克風" : "不錄麥克風"}</option>
            </select>
          </label>
          <fieldset className="field" data-testid="system-source">
            <legend>
              對方的聲音
              <Button look="quiet" onClick={() => void load()}>
                <RefreshCw size={14} />
                重新整理清單
              </Button>
            </legend>
            {access.app_access === "unsupported" ? (
              outputs.length > 0 && <p className="hint">這台電腦的系統不能只錄一個 App，請錄整台電腦的聲音。開會時先關掉音樂和通知。</p>
            ) : (
              <>
                <div className="choice-head">只錄一個 App</div>
                {apps.length === 0 && <p className="hint">沒有找到正在執行的 App。先打開會議軟體，再重新整理清單。</p>}
                {apps.map((a) => choice(a, a.name, playing.has(a.id) ? "正在播放聲音" : undefined))}
              </>
            )}
            {outputs.length > 0 && <div className="choice-head">錄整台電腦的聲音</div>}
            {outputs.map((o) => choice(o, o.name, "音樂和通知聲也會錄進去"))}
            {access.output_access === "unsupported" && access.app_access === "unsupported" && <p className="hint">這台電腦的系統不能錄電腦播放的聲音，只能錄麥克風。{OS === "macos" && "更新到 macOS 14.2 以上就可以。"}</p>}
            <div className="choice-head">現場會議</div>
            {choice(null, "不錄電腦的聲音")}
          </fieldset>
        </div>
        <aside className="prepare-side">
          <div className="tell">
            <h2>先告訴大家會錄音</h2>
            <p>錄音前要讓每位與會者知道並同意。</p>
            <CopyAnnouncement />
          </div>
          <Button look="record" className="big" disabled={busy || nothing || !online} onClick={() => void start()} data-testid="start-recording">
            <span className="rec-dot" aria-hidden="true" />
            {busy ? "正在開始…" : "開始錄音"}
          </Button>
          {nothing && <p className="hint">至少要選一個聲音。</p>}
        </aside>
      </main>
    </>
  );
}

function CopyAnnouncement() {
  const { toast, fail } = useApp();
  return (
    <Button onClick={() => void copyText(ANNOUNCEMENT).then(() => toast({ text: "已複製，可以貼到會議的聊天室。", tone: "note" }), fail)}>
      <Copy size={15} />
      複製告知訊息
    </Button>
  );
}

function PermissionNotices({ access, onAgain }: { readonly access: CaptureSources; readonly onAgain: () => void }) {
  const steps = PERMISSION_STEPS[OS];
  const microphone = (a: Access) => access.microphone_access === a;
  const system = (a: Access) => access.output_access === a || access.app_access === a;
  const again = <Button onClick={onAgain}>重新檢查</Button>;
  return (
    <>
      {microphone("permission_refused") && (
        <Notice tone="warn" action={again}>
          <strong>麥克風沒有開放，你的聲音錄不到。</strong>
          {steps.microphone}
        </Notice>
      )}
      {system("permission_refused") && (
        <Notice tone="warn" action={again}>
          <strong>系統聲音沒有開放，對方的聲音錄不到。</strong>
          {steps.system}
        </Notice>
      )}
      {microphone("unsupported") && <Notice tone="warn">這台電腦的系統不能錄麥克風，只能錄電腦播放的聲音。</Notice>}
      {(microphone("permission_needed") || system("permission_needed")) && (
        <Notice tone="note">
          <strong>第一次錄音，系統會問你要不要允許。</strong>
          {OS === "macos"
            ? `按「開始錄音」之後，macOS 會跳出視窗。${microphone("permission_needed") ? "麥克風" : ""}${microphone("permission_needed") && system("permission_needed") ? "和" : ""}${system("permission_needed") ? "系統錄音" : ""}的詢問請按「允許」。建議在會議開始前先試錄一次。`
            : "按「開始錄音」之後，請在系統跳出的視窗按「允許」。建議在會議開始前先試錄一次。"}
        </Notice>
      )}
    </>
  );
}

type Live = Extract<Recording, { readonly kind: "recording" | "stopping" }>;

function Running({ state }: { readonly state: Live }) {
  const { recorder, toast, fail, online } = useApp();
  const { list } = useStore(recorder.captions);
  const failed = state.failed;
  const now = useNow(state.kind === "recording" && !failed);
  const scroller = useRef<HTMLDivElement>(null);
  const { stuck, toEnd } = useStickToEnd(scroller, list);
  const stopping = state.kind === "stopping";
  const stop = async () => {
    try {
      const result = await recorder.stop(online);
      if (!result) return;
      if (result.problem) toast({ text: result.problem, tone: "bad" });
      go(online ? { kind: "meeting", id: result.meeting } : { kind: "home" });
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <Top title={<h1>{state.meeting.title}</h1>} back={() => go({ kind: "home" })}>
        <span className="quiet">要記得告訴大家正在錄音</span>
        <CopyAnnouncement />
      </Top>
      <div className="live-status">
        <span className="rec-clock" data-testid="rec-clock">
          {!failed && <span className="rec-dot" aria-hidden="true" />}
          {clock((failed?.at ?? now) - state.began)}
        </span>
        {!failed && <Meters microphone={state.microphone} system={state.system} />}
        <Button look="record" className="big" onClick={() => void stop()} disabled={stopping} data-testid="stop-recording">
          <Square size={15} fill="currentColor" />
          {stopping ? "正在存檔…" : "停止並整理"}
        </Button>
      </div>
      {failed && (
        <Notice tone="bad">
          <strong>錄音停下來了。</strong>
          {failed.message} 按「停止並整理」會保留已經錄到的部分。
        </Notice>
      )}
      {!failed && <SoundNotices now={now} />}
      {!failed && state.live === "failed" && (
        <Notice tone="warn" action={<Button onClick={() => void recorder.startLive()}>再試一次</Button>}>
          <strong>即時字幕沒有啟動，錄音照常進行。</strong>
          {state.live_problem} 停止後一樣會整理出完整的逐字稿。
        </Notice>
      )}
      <main className="live" ref={scroller} tabIndex={0} aria-label="即時字幕">
        {list.length === 0 ? <LiveWaiting live={state.live} /> : <Captions list={list} />}
      </main>
      {!stuck && (
        <Button look="main" className="to-end" onClick={toEnd} data-testid="to-newest">
          <ArrowDown size={15} />
          回到最新的字幕
        </Button>
      )}
    </>
  );
}

const TRACKS = [
  ["mic", "我方", "檢查麥克風有沒有插好。接回來就會繼續錄。"],
  ["system", "對方", "檢查耳機、喇叭或錄的 App 還在不在。接回來就會繼續錄。"],
] as const;
const TOLD_FOR_MS = 10_000;

/** What happened to the sound. A lost source stays until it is back, the rest goes away by itself. */
function SoundNotices({ now }: { readonly now: number }) {
  const { sources, slept } = useStore(useApp().recorder.sound);
  const fresh = (told: number | null) => told !== null && now - told < TOLD_FOR_MS;
  return (
    <>
      {TRACKS.map(([track, side, advice]) => {
        const source = sources[track];
        if (source.kind === "lost")
          return (
            <Notice tone="warn" key={track}>
              <strong>{side}的聲音斷了，錄音還在進行。</strong>
              {advice}
            </Notice>
          );
        return source.kind === "live" && fresh(source.told) ? (
          <Notice tone="note" key={track}>
            <strong>{side}的聲音現在錄的是「{source.device}」。</strong>
          </Notice>
        ) : null;
      })}
      {slept && fresh(slept.told) && (
        <Notice tone="note">
          <strong>電腦剛才睡著了，有 {span(slept.ms)}沒有錄到。</strong>
          現在已經繼續錄音。
        </Notice>
      )}
    </>
  );
}

function LiveWaiting({ live }: { readonly live: Live["live"] }) {
  const text = { on: "有人說話時，字幕會出現在這裡。", off: "正在準備即時字幕，錄音已經開始。", failed: "這次沒有即時字幕。聲音正在錄，可以放心開會。" }[live];
  return <p className="quiet waiting">{text}</p>;
}

const SILENT = 0.004;
const SILENT_FOR_MS = 15_000;

/** Speech is quiet on a straight scale, so the bar follows decibels from -60 to 0. */
const height = (level: number) => (level <= 0.001 ? 0 : Math.min(1, 1 + (20 * Math.log10(level)) / 60));

function Meters({ microphone, system }: { readonly microphone: boolean; readonly system: boolean }) {
  const [levels, setLevels] = useState<Levels>({ mic: 0, system: 0 });
  const { sources } = useStore(useApp().recorder.sound);
  const heard = useRef({ mic: Date.now(), system: Date.now() });
  useEffect(() => {
    const stop = onLevels((l) => {
      if (l.mic > SILENT) heard.current.mic = Date.now();
      if (l.system > SILENT) heard.current.system = Date.now();
      setLevels(l);
    });
    return () => void stop.then((off) => off());
  }, []);
  const now = useNow(true);
  const quiet = (at: number) => now - at > SILENT_FOR_MS;
  return (
    <div className="meters">
      <Meter name="我方" on={microphone} source={sources.mic} level={levels.mic} warning={quiet(heard.current.mic) ? "一直沒有聲音，檢查麥克風是不是靜音" : null} />
      <Meter name="對方" on={system} source={sources.system} level={levels.system} warning={quiet(heard.current.system) ? "一直沒有聲音，檢查選的 App 對不對" : null} />
    </div>
  );
}

function Meter({ name, on, source, level, warning }: { readonly name: string; readonly on: boolean; readonly source: Source; readonly level: number; readonly warning: string | null }) {
  return (
    <div className="meter">
      <span>{name}</span>
      {on ? (
        <span className="meter-bar" role="meter" aria-label={`${name}的音量`} aria-valuemin={0} aria-valuemax={1} aria-valuenow={Number(level.toFixed(2))}>
          <span style={{ transform: `scaleX(${height(level).toFixed(3)})` }} />
        </span>
      ) : (
        <span className="quiet">沒有錄</span>
      )}
      {on && source.kind !== "lost" && warning && <span className="meter-warning">{warning}</span>}
      {on && source.kind === "live" && !warning && <span className="quiet meter-source">{source.device}</span>}
    </div>
  );
}

