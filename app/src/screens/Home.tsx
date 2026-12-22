import { useCallback, useEffect, useState } from "react";
import { FileAudio, FolderInput, Mic, MoreHorizontal, Pencil, Settings as Gear, Trash2 } from "lucide-react";
import { onFileDrop, pickAudioFile, stopCapture } from "../api/shell";
import type { Meeting } from "../api/types";
import { missing } from "../api/setup";
import { clock, titleFromPath, when } from "../logic/format";
import { type JobState, STEP_NAMES, stepOf } from "../logic/job";
import { go, useApp } from "../state/app";
import { useStore } from "../state/store";
import { Button, Dialog, Empty, IconButton, Notice, Progress, Top, openMenu } from "../ui/kit";
import type { Loaded } from "../ui/hooks";

const AUDIO_FILE = /\.(wav|mp3|m4a|aac|flac|ogg|opus|wma|mp4|mkv|mov|webm)$/i;

export function Home() {
  const { api, online, jobs, recorder, fail, toast, tick, setup } = useApp();
  const [meetings, setMeetings] = useState<Loaded<readonly Meeting[]>>({ kind: "loading" });
  const [importing, setImporting] = useState<readonly string[] | null>(null);
  const [renaming, setRenaming] = useState<Meeting | null>(null);
  const [removing, setRemoving] = useState<Meeting | null>(null);
  const [over, setOver] = useState(false);
  const states = useStore(jobs.states);
  const recording = useStore(recorder.state);

  const load = useCallback(async () => {
    try {
      const value = await api.meetings();
      setMeetings({ kind: "loaded", value });
      for (const m of value.toReversed()) {
        if (m.state !== "processing") continue;
        const { active_job } = await api.meeting(m.id);
        if (active_job) jobs.follow(api, m.id, active_job);
      }
    } catch (error) {
      setMeetings((now) => (now.kind === "loaded" ? now : { kind: "failed", error }));
    }
  }, [api, jobs]);
  useEffect(() => void load(), [load, tick]);

  const take = useCallback(
    (paths: readonly string[]) => {
      const files = paths.filter((p) => AUDIO_FILE.test(p));
      if (files.length > 0) setImporting(files);
      else toast({ text: "這不是錄音檔。可以匯入 mp3、m4a、wav、mp4 這類的檔案。", tone: "bad" });
    },
    [toast],
  );
  useEffect(() => {
    const stop = onFileDrop({ over: setOver, drop: take });
    return () => void stop.then((off) => off());
  }, [take]);

  const pick = async () => {
    try {
      const path = await pickAudioFile();
      if (path) setImporting([path]);
    } catch (e) {
      fail(e);
    }
  };
  const process = async (m: Meeting) => {
    try {
      if (m.state === "recording") {
        // The page may have been loaded again while the shell still records.
        await stopCapture().catch(() => undefined);
        await api.recorded(m.id);
      }
      jobs.follow(api, m.id, await api.process(m.id));
      await load();
    } catch (e) {
      fail(e);
    }
  };

  const own = recording.kind === "recording" || recording.kind === "stopping" ? recording.meeting.id : null;
  const lacking = setup ? missing(setup) : [];
  return (
    <>
      <Top title={<h1>會議</h1>}>
        <IconButton label="設定" onClick={() => go({ kind: "settings" })} data-testid="open-settings">
          <Gear size={18} />
        </IconButton>
      </Top>
      <main className="home">
        <div className="starts">
          <Button look="record" onClick={() => go({ kind: "record" })} data-testid="new-recording">
            <Mic size={18} />
            {own ? "回到錄音" : "開始錄音"}
          </Button>
          <Button look="plain" onClick={() => void pick()} disabled={!online} data-testid="import">
            <FolderInput size={18} />
            匯入錄音檔
          </Button>
          <span className="quiet">也可以把檔案拖進這個視窗。</span>
        </div>
        {lacking.length > 0 && (
          <Notice tone="warn" action={<Button onClick={() => go({ kind: "setup" })}>下載模型</Button>}>
            還沒下載整理會議需要的模型。現在可以先錄音，下載完再整理。
          </Notice>
        )}
        {meetings.kind === "loading" && <p className="quiet pad">正在讀取會議…</p>}
        {meetings.kind === "failed" && (
          <Empty title="讀不到會議清單">
            <p>會議都還在電腦裡，只是這次沒有讀到。</p>
            <Button onClick={() => void load()}>再讀一次</Button>
          </Empty>
        )}
        {meetings.kind === "loaded" && meetings.value.length === 0 && (
          <Empty title="還沒有會議">
            <p>正要開會就按「開始錄音」，已經有錄音檔就匯入。整理好之後，逐字稿和會議紀錄會出現在這裡。所有內容都留在這台電腦。</p>
          </Empty>
        )}
        {meetings.kind === "loaded" && meetings.value.length > 0 && (
          <ul className="meetings" data-testid="meetings">
            {meetings.value.map((m) => (
              <li key={m.id} data-testid={`meeting-${m.id}`}>
                <a href={`#/meeting/${m.id}`} onClick={(e) => m.id === own && (e.preventDefault(), go({ kind: "record" }))}>
                  <span className="m-icon" title={m.source === "recorded" ? "在這個 App 錄的" : "匯入的檔案"}>
                    {m.source === "recorded" ? <Mic size={16} /> : <FileAudio size={16} />}
                  </span>
                  <span className="m-title">{m.title}</span>
                  <span className="m-when">{when(m.created_at)}</span>
                  <span className="m-length">{m.duration_ms > 0 ? clock(m.duration_ms) : ""}</span>
                </a>
                <Status meeting={m} job={states[m.id]} own={m.id === own} onProcess={() => void process(m)} online={online} />
                <IconButton
                  label={`「${m.title}」的其他動作`}
                  disabled={!online || m.id === own}
                  onClick={(e) =>
                    openMenu(e.currentTarget, m.title, [
                      { label: "改名稱", icon: <Pencil size={15} />, run: () => setRenaming(m) },
                      { label: "刪除會議", icon: <Trash2 size={15} />, danger: true, run: () => setRemoving(m) },
                    ])
                  }
                >
                  <MoreHorizontal size={18} />
                </IconButton>
              </li>
            ))}
          </ul>
        )}
      </main>
      {over && (
        <div className="drop-here" aria-hidden="true">
          放開就匯入錄音檔
        </div>
      )}
      {importing && <ImportDialog paths={importing} onClose={() => setImporting(null)} onDone={() => void load()} />}
      {renaming && (
        <RenameDialog
          title={renaming.title}
          onClose={() => setRenaming(null)}
          onSave={(title) => void api.change(renaming.id, { title }).then(load, fail)}
        />
      )}
      {removing && (
        <Dialog
          title="要刪除這場會議嗎？"
          onClose={() => setRemoving(null)}
          footer={
            <>
              <Button onClick={() => setRemoving(null)}>不要刪除</Button>
              <Button
                look="danger"
                data-testid="confirm-delete"
                onClick={() => {
                  setRemoving(null);
                  jobs.forget(removing.id);
                  void api.remove(removing.id).then(load, fail);
                }}
              >
                刪除會議
              </Button>
            </>
          }
        >
          <p>「{removing.title}」的錄音、逐字稿和會議紀錄都會刪掉，刪掉後找不回來。</p>
        </Dialog>
      )}
    </>
  );
}

function Status(props: { readonly meeting: Meeting; readonly job: JobState | undefined; readonly own: boolean; readonly online: boolean; readonly onProcess: () => void }) {
  const { meeting: m, job } = props;
  if (props.own) return <span className="m-state rec">錄音中</span>;
  switch (m.state) {
    case "done":
      return <span className="m-state">已整理</span>;
    case "processing": {
      const step = job?.kind === "running" ? stepOf(job.step) : null;
      return (
        <span className="m-state m-running">
          <span>{job?.kind === "running" ? `${step ? STEP_NAMES[step] : "整理中"} ${Math.floor(job.overall * 100)}%` : "排隊中"}</span>
          <Progress value={job?.kind === "running" ? job.overall : 0} label={`「${m.title}」的整理進度`} />
        </span>
      );
    }
    case "failed":
      return <span className="m-state bad">整理失敗</span>;
    case "ready":
    case "recording":
      return (
        <span className="m-state m-todo">
          {m.state === "recording" ? "錄音中斷過" : "還沒整理"}
          <Button onClick={props.onProcess} disabled={!props.online}>
            開始整理
          </Button>
        </span>
      );
  }
}

function RenameDialog(props: { readonly title: string; readonly onClose: () => void; readonly onSave: (title: string) => void }) {
  const [title, setTitle] = useState(props.title);
  const save = () => {
    if (title.trim() !== "" && title.trim() !== props.title) props.onSave(title.trim());
    props.onClose();
  };
  return (
    <Dialog
      title="改會議名稱"
      onClose={props.onClose}
      footer={
        <>
          <Button onClick={props.onClose}>取消</Button>
          <Button look="main" type="submit" onClick={save}>
            儲存
          </Button>
        </>
      }
    >
      <label className="field">
        名稱
        <input value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
      </label>
    </Dialog>
  );
}

/** The number of people is optional. The more exact it is, the better the speakers are told apart. */
export function PeopleField({ value, onChange }: { readonly value: number | null; readonly onChange: (n: number | null) => void }) {
  return (
    <label className="field">
      有幾個人說話
      <select value={value ?? ""} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} data-testid="people">
        <option value="">不確定，自動估計</option>
        {Array.from({ length: 16 }, (_, i) => i + 1).map((n) => (
          <option key={n} value={n}>
            {n} 人
          </option>
        ))}
      </select>
      <small>知道人數就選，比較不會把兩個人當成同一個人。</small>
    </label>
  );
}

function ImportDialog({ paths, onClose, onDone }: { readonly paths: readonly string[]; readonly onClose: () => void; readonly onDone: () => void }) {
  const { api, jobs } = useApp();
  const [title, setTitle] = useState(titleFromPath(paths[0] ?? ""));
  const [people, setPeople] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const { fail } = useApp();
  const one = paths.length === 1;
  const start = async () => {
    setBusy(true);
    setProblem("");
    try {
      for (const path of paths) {
        const name = one ? title.trim() : titleFromPath(path);
        const meeting = await api.importFile({ path, ...(name === "" ? {} : { title: name }), ...(people === null ? {} : { speaker_count: people }) });
        await api.process(meeting.id).then((job) => jobs.follow(api, meeting.id, job), fail);
      }
      onClose();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
    onDone();
  };
  return (
    <Dialog
      title={one ? "匯入錄音檔" : `匯入 ${paths.length} 個錄音檔`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button look="main" type="submit" disabled={busy} onClick={() => void start()} data-testid="start-import">
            {busy ? "正在匯入…" : "匯入並整理"}
          </Button>
        </>
      }
    >
      {problem !== "" && <Notice tone="bad">{problem}</Notice>}
      {one ? (
        <label className="field">
          會議名稱
          <input value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>
      ) : (
        <ul className="files">
          {paths.map((p) => (
            <li key={p}>{titleFromPath(p)}</li>
          ))}
        </ul>
      )}
      <PeopleField value={people} onChange={setPeople} />
    </Dialog>
  );
}
