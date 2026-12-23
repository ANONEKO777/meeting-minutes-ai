import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Setup } from "./api/setup";
import { missing } from "./api/setup";
import { type Api, messageOf } from "./api/client";
import { clock } from "./logic/format";
import { type Toast, AppProvider, type View, go, useHash, viewOf } from "./state/app";
import { type Connection, watchConnection } from "./state/connection";
import { DOWNLOADS, Jobs } from "./state/jobs";
import { Names } from "./state/names";
import { Player } from "./state/player";
import { Recorder } from "./state/recorder";
import { Store, useStore } from "./state/store";
import { Button, Empty, MenuHost, Notice, ToastHost } from "./ui/kit";
import { useNow } from "./ui/hooks";
import { Home } from "./screens/Home";
import { MeetingScreen } from "./screens/Meeting";
import { RecordScreen } from "./screens/Record";
import { SettingsScreen } from "./screens/Settings";
import { SetupScreen } from "./screens/Setup";

const SETUP_LATER = "minutes.setup.later";

export function App() {
  const [{ connection, player, jobs, recorder, names }] = useState(() => ({
    connection: new Store<Connection>({ kind: "starting", slow: false, problem: null }),
    player: new Player(),
    jobs: new Jobs(),
    recorder: new Recorder(),
    names: new Names(),
  }));
  const link = useStore(connection);
  const hash = useHash();
  const view = viewOf(hash);
  const [toast, setToast] = useState<(Toast & { readonly key: number }) | null>(null);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [tick, setTick] = useState(0);
  const count = useRef(0);

  useEffect(() => watchConnection(connection), [connection]);
  const api = link.kind === "starting" ? null : link.api;

  const say = useCallback((t: Toast) => setToast({ ...t, key: ++count.current }), []);
  const fail = useCallback((e: unknown) => say({ text: messageOf(e), tone: "bad" }), [say]);
  const closeToast = useCallback(() => setToast(null), []);
  // What it offers is about the screen it came from.
  useEffect(() => setToast((t) => (t?.action ? null : t)), [hash]);
  const readSetup = useCallback(
    async (from: Api) => {
      const s = await from.setup();
      setSetup(s);
      if (s.active_download) jobs.follow(from, DOWNLOADS, s.active_download);
      return s;
    },
    [jobs],
  );
  const reloadSetup = useCallback(async () => {
    if (api) await readSetup(api);
  }, [api, readSetup]);

  useEffect(() => {
    if (!api) return;
    recorder.use(api);
    void names.use(api).catch(fail);
    void readSetup(api).then((s) => {
      if (missing(s).length > 0 && window.localStorage.getItem(SETUP_LATER) === null && viewOf(window.location.hash).kind === "home") go({ kind: "setup" });
    }, fail);
  }, [api, recorder, names, readSetup, fail]);

  useEffect(() => {
    jobs.onEnd = (key) => {
      if (key === DOWNLOADS) void reloadSetup().catch(fail);
      setTick((t) => t + 1);
    };
  }, [jobs, reloadSetup, fail]);

  const app = useMemo(
    () => api && { api, online: link.kind === "ready", player, jobs, recorder, names, toast: say, fail, setup, reloadSetup, tick },
    [api, link.kind, player, jobs, recorder, names, say, fail, setup, reloadSetup, tick],
  );

  if (!app) return <Starting slow={link.kind === "starting" && link.slow} problem={link.kind === "starting" ? link.problem : null} />;
  return (
    <AppProvider value={app}>
      {link.kind === "stopped" && (
        <Notice tone="bad">
          <strong>背景服務停止了，正在重新連線。</strong>
          現在看得到的內容不受影響，但暫時不能修改。正在錄的音會繼續錄。一直連不上的話，請重新開啟 App。
        </Notice>
      )}
      <RecordingBar recorder={recorder} view={view} />
      <Screen view={view} />
      <ToastHost toast={toast} onClose={closeToast} />
      <MenuHost />
    </AppProvider>
  );
}

function Screen({ view }: { readonly view: View }) {
  switch (view.kind) {
    case "home":
      return <Home />;
    case "record":
      return <RecordScreen />;
    case "settings":
      return <SettingsScreen />;
    case "setup":
      return (
        <SetupScreen
          onLater={() => {
            window.localStorage.setItem(SETUP_LATER, "1");
            go({ kind: "home" });
          }}
        />
      );
    case "meeting":
      return <MeetingScreen key={view.id} id={view.id} />;
  }
}

function Starting({ slow, problem }: { readonly slow: boolean; readonly problem: string | null }) {
  return (
    <main className="center" aria-busy="true">
      {slow || problem !== null ? (
        <Empty title={problem === null ? "背景服務一直沒有啟動" : "背景服務沒有啟動"}>
          {problem !== null && <p>{problem}</p>}
          <p>App 會繼續嘗試。如果再等一下還是這樣，請關閉 App 後重新開啟。防毒軟體有時會擋住背景服務，請檢查它的隔離紀錄。</p>
          <Button onClick={() => window.location.reload()}>重新嘗試</Button>
        </Empty>
      ) : (
        <p className="quiet">正在啟動…</p>
      )}
    </main>
  );
}

/** Says on every other screen that the recording goes on. */
function RecordingBar({ recorder, view }: { readonly recorder: Recorder; readonly view: View }) {
  const state = useStore(recorder.state);
  const now = useNow(state.kind === "recording" && view.kind !== "record");
  if (view.kind === "record" || (state.kind !== "recording" && state.kind !== "stopping")) return null;
  return (
    <button type="button" className="recording-bar" onClick={() => go({ kind: "record" })}>
      <span className="rec-dot" aria-hidden="true" />
      錄音中 {clock(now - state.began)}
      <span className="bar-action">回到錄音畫面</span>
    </button>
  );
}
