import { useMemo } from "react";
import type { Transcript } from "../api/types";
import { clock, nameOf, percent, slotOf, span } from "../logic/format";
import { lineAt } from "../logic/lines";
import { speakerShares, talkPath } from "../logic/stats";
import { useApp } from "../state/app";
import { Empty } from "../ui/kit";

export function StatsTab({ transcript, duration_ms }: { readonly transcript: Transcript; readonly duration_ms: number }) {
  const { player } = useApp();
  const { speakers, utterances } = transcript;
  const rows = useMemo(() => speakerShares(transcript).map((s) => ({ ...s, path: talkPath(utterances, s.speaker_id) })), [transcript, utterances]);
  if (rows.length === 0) {
    return (
      <Empty title="沒有可以統計的發言">
        <p>這場會議沒有辨識出任何一句話。</p>
      </Empty>
    );
  }
  const most = Math.max(...rows.map((r) => r.share));
  const total = Math.max(1, duration_ms, utterances.at(-1)?.end_ms ?? 0);
  return (
    <div className="stats">
      <header>
        <h2>
          發言時間 <span className="badge">估計值</span>
        </h2>
        <p className="quiet">依逐字稿每一句的時間推算。說話者標錯、同時說話和句子裡的停頓都會影響結果，只適合看大概。</p>
      </header>
      <table>
        <thead>
          <tr>
            <th scope="col">說話者</th>
            <th scope="col">占比</th>
            <th scope="col" className="num">
              時間
            </th>
            <th scope="col" className="num">
              發言次數
            </th>
            <th scope="col" className="num">
              最長一次
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.speaker_id ?? "none"}>
              <th scope="row" className={`dot-${slotOf(speakers, r.speaker_id)}`}>
                {nameOf(speakers, r.speaker_id)}
              </th>
              <td>
                <span className="bar">
                  <span className={`fill-${slotOf(speakers, r.speaker_id)}`} style={{ width: `${(r.share / most) * 78}%` }} />
                  {percent(r.share)}
                </span>
              </td>
              <td className="num">{span(r.ms)}</td>
              <td className="num">{r.turns}</td>
              <td className="num">{span(r.longest_ms)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h2>誰在什麼時候說話</h2>
      <p className="quiet">按一下就從那裡播放。</p>
      <div className="lanes">
        {rows.map((r) => {
          const name = nameOf(speakers, r.speaker_id);
          return (
            <div key={r.speaker_id ?? "none"} className="lane">
              <span className="lane-name">{name}</span>
              <svg
                viewBox={`0 0 ${total / 1000} 1`}
                preserveAspectRatio="none"
                role="img"
                aria-label={`${name}的發言分布`}
                onClick={(e) => {
                  const box = e.currentTarget.getBoundingClientRect();
                  const at = ((e.clientX - box.left) / box.width) * total;
                  const own = utterances.filter((u) => u.speaker_id === r.speaker_id);
                  player.play(own[Math.max(0, lineAt(own, at))]?.start_ms ?? at);
                }}
              >
                <path d={r.path} transform="translate(0 0.5)" className={`stroke-${slotOf(speakers, r.speaker_id)}`} />
              </svg>
            </div>
          );
        })}
        <div className="lane-axis" aria-hidden="true">
          {[0, 0.25, 0.5, 0.75, 1].map((f) => (
            <span key={f}>{clock(total * f)}</span>
          ))}
        </div>
      </div>
    </div>
  );
}
