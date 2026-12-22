import { useState } from "react";
import { type Hardware, type Model, type Setup, missing, totalBytes } from "../api/setup";
import { bytes, memory } from "../logic/format";
import { ended } from "../logic/job";
import { go, useApp } from "../state/app";
import { DOWNLOADS } from "../state/jobs";
import { useStorePart } from "../state/store";
import { Button, Notice, Progress, Top, cx } from "../ui/kit";

/** What the models are, and the button that downloads the ones that are missing. The first start and the settings share it. */
export function Models() {
  const { api, jobs, setup, online, fail } = useApp();
  const job = useStorePart(jobs.states, (s) => s[DOWNLOADS]);
  const [asking, setAsking] = useState(false);
  if (!setup) return <p className="quiet">正在檢查這台電腦…</p>;
  const lacking = missing(setup);
  const running = job !== undefined && !ended(job);
  const size = totalBytes(lacking);
  const tight = setup.hardware.disk_free_bytes < size * 1.1;
  const start = async () => {
    setAsking(true);
    try {
      jobs.follow(api, DOWNLOADS, await api.download(lacking.map((m) => m.id)));
    } catch (e) {
      fail(e);
    }
    setAsking(false);
  };
  return (
    <>
      <ul className="models" data-testid="models">
        {setup.models.map((m) => (
          <ModelRow key={m.id} model={m} now={job?.kind === "running" && job.step === m.id ? job.fraction : null} />
        ))}
      </ul>
      {job?.kind === "failed" && (
        <Notice tone="bad">
          <strong>下載沒有完成。</strong>
          {job.message} 再按一次下載會接著下載。
        </Notice>
      )}
      {running ? (
        <div className="downloading" data-testid="downloading">
          <Progress value={job.kind === "running" ? job.overall : 0} label="下載進度" />
          <span>{job.kind === "running" ? `已下載 ${Math.floor(job.overall * 100)}%` : "準備下載…"}</span>
        </div>
      ) : (
        lacking.length > 0 && (
          <>
            {tight && (
              <Notice tone="warn">
                磁碟空間不夠。需要 {bytes(size)}，現在剩 {bytes(setup.hardware.disk_free_bytes)}。請先清出空間。
              </Notice>
            )}
            <Button look="main" className="big" onClick={() => void start()} disabled={!online || asking || tight} data-testid="download">
              下載 {bytes(size)}
            </Button>
          </>
        )
      )}
    </>
  );
}

function ModelRow({ model: m, now }: { readonly model: Model; readonly now: number | null }) {
  return (
    <li className={cx(m.state)}>
      <div>
        <strong>{m.purpose}</strong>
        <span className="quiet">
          {m.name}・授權 {m.license}
        </span>
      </div>
      <span className="num">{bytes(m.size_bytes)}</span>
      <span className="model-state">{m.state === "installed" ? "已下載" : now === null ? "還沒下載" : `${Math.floor(now * 100)}%`}</span>
    </li>
  );
}

/** The computer, what suits it, and what will not work well on it. */
export function Computer({ setup: { hardware, profile } }: { readonly setup: Setup }) {
  return (
    <>
      <HardwareFacts hardware={hardware} />
      <p>
        使用「{profile.label}」。{profile.reason}
      </p>
      {profile.warnings.map((w) => (
        <Notice key={w} tone="warn">
          {w}
        </Notice>
      ))}
    </>
  );
}

function HardwareFacts({ hardware: h }: { readonly hardware: Hardware }) {
  return (
    <dl className="facts">
      <dt>顯示卡</dt>
      <dd>{h.gpu_name ? `${h.gpu_name}${h.vram_bytes === null ? "" : `，${memory(h.vram_bytes)}`}` : "沒有找到可用的顯示卡，會用處理器執行"}</dd>
      <dt>記憶體</dt>
      <dd>{h.ram_bytes > 0 ? memory(h.ram_bytes) : "不確定"}</dd>
      <dt>磁碟剩餘空間</dt>
      <dd>{bytes(h.disk_free_bytes)}</dd>
    </dl>
  );
}

export function SetupScreen({ onLater }: { readonly onLater: () => void }) {
  const { setup, jobs } = useApp();
  const downloading = useStorePart(jobs.states, (s) => s[DOWNLOADS] !== undefined && !ended(s[DOWNLOADS]));
  const ready = setup !== null && missing(setup).length === 0;
  return (
    <>
      <Top title={<h1>第一次使用</h1>} />
      <main className="page setup">
        <p className="lead">先下載整理會議要用的模型。只需要下載一次，之後不用網路。會議的聲音和文字都不會離開這台電腦。</p>
        <h2>這台電腦</h2>
        {setup && <Computer setup={setup} />}
        <h2>要下載的模型</h2>
        <Models />
        <div className="row">
          {ready ? (
            <Button look="main" className="big" onClick={() => go({ kind: "home" })} data-testid="setup-done">
              開始使用
            </Button>
          ) : (
            <Button look="quiet" className="flush" onClick={onLater} data-testid="setup-later">
              {downloading ? "先進去看看，下載會在背景繼續" : "以後再下載，先進去看看"}
            </Button>
          )}
        </div>
      </main>
    </>
  );
}
