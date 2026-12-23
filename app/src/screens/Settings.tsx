import { useState } from "react";
import { Copy } from "lucide-react";
import { messageOf } from "../api/client";
import { type UpdateAnswer, openDataFolder, updateCheck, updateInstall } from "../api/shell";
import { ended } from "../logic/job";
import { go, useApp } from "../state/app";
import { useStore } from "../state/store";
import { Button, Notice, Top, copyText } from "../ui/kit";
import { NameList } from "./Names";
import { Computer, Models } from "./Setup";

export function SettingsScreen() {
  const { setup, toast, fail } = useApp();
  return (
    <>
      <Top title={<h1>設定</h1>} back={() => go({ kind: "home" })} />
      <main className="page">
        <section>
          <h2>詞彙表</h2>
          <NameList />
        </section>
        <section>
          <h2>模型</h2>
          <Models />
        </section>
        <section>
          <h2>這台電腦</h2>
          {setup && <Computer setup={setup} />}
        </section>
        <section>
          <h2>資料夾</h2>
          <p>錄音、逐字稿和會議紀錄都存在這裡。要備份就複製整個資料夾。</p>
          {setup && (
            <div className="folder">
              <code>{setup.folder}</code>
              <Button onClick={() => void openDataFolder().catch(fail)}>打開資料夾</Button>
              <Button onClick={() => void copyText(setup.folder).then(() => toast({ text: "已複製資料夾位置。", tone: "note" }), fail)}>
                <Copy size={15} />
                複製位置
              </Button>
            </div>
          )}
        </section>
        <section>
          <h2>更新</h2>
          <Updates />
        </section>
      </main>
    </>
  );
}

type Phase = { readonly kind: "idle" | "checking" } | { readonly kind: "failed"; readonly message: string } | { readonly kind: "answered" | "installing"; readonly answer: UpdateAnswer };

function Updates() {
  const { jobs, recorder } = useApp();
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const recording = useStore(recorder.state).kind !== "idle";
  const working = Object.values(useStore(jobs.states)).some((s) => !ended(s));
  const check = async () => {
    setPhase({ kind: "checking" });
    try {
      setPhase({ kind: "answered", answer: await updateCheck() });
    } catch (e) {
      setPhase({ kind: "failed", message: messageOf(e) });
    }
  };
  const install = async (answer: UpdateAnswer) => {
    setPhase({ kind: "installing", answer });
    try {
      await updateInstall();
    } catch (e) {
      setPhase({ kind: "failed", message: messageOf(e) });
    }
  };
  const answer = phase.kind === "answered" || phase.kind === "installing" ? phase.answer : null;
  return (
    <>
      <p>檢查更新時只會讀取版本資訊，不會送出會議內容。</p>
      {phase.kind === "failed" && <Notice tone="bad">{phase.message}</Notice>}
      {answer?.state === "upToDate" && <p role="status">已經是最新版（{answer.current}）。</p>}
      {answer?.state === "notConfigured" && <p role="status">這個版本（{answer.current}）不能自動更新。請從下載網頁取得新版，安裝後會議都還在。</p>}
      {answer?.state === "available" ? (
        <div className="update">
          <p>
            有新版 <strong>{answer.version}</strong>，現在用的是 {answer.current}。
          </p>
          {answer.notes && <p className="notes">{answer.notes}</p>}
          <Button look="main" onClick={() => void install(answer)} disabled={phase.kind === "installing" || recording || working} data-testid="update-install">
            {phase.kind === "installing" ? "正在下載並安裝…" : "更新並重新開啟"}
          </Button>
          {(recording || working) && <p className="hint">{recording ? "錄音停止後才能更新。" : "整理或下載完成後才能更新。"}</p>}
        </div>
      ) : (
        <Button onClick={() => void check()} disabled={phase.kind === "checking"} data-testid="update-check">
          {phase.kind === "checking" ? "正在檢查…" : "檢查更新"}
        </Button>
      )}
    </>
  );
}
