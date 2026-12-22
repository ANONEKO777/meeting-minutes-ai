import { type PointerEvent, memo, useEffect, useMemo, useState } from "react";
import { Pause, Play } from "lucide-react";
import type { Minutes, Transcript } from "../api/types";
import { clock, nameOf, slotOf } from "../logic/format";
import { lineAt } from "../logic/lines";
import { talkPath } from "../logic/stats";
import { useApp } from "../state/app";
import { RATES, usePlayer } from "../state/player";
import { IconButton, openMenu } from "../ui/kit";

const JUMP_MS = 5000;

const typing = (e: Event) => e.target instanceof HTMLElement && e.target.closest("input, textarea, select, button, summary, a, dialog, [role=button], .menu") !== null;

/** The playback bar. Its track shows who talks when, so a person can aim at a voice. */
export function PlayerBar(props: { readonly transcript: Transcript | null; readonly minutes: Minutes | null; readonly onShow: () => void; readonly showing: boolean }) {
  const { player, online } = useApp();
  const { transcript } = props;
  const url = usePlayer(player, (s) => s.url);
  const status = usePlayer(player, (s) => s.status);
  const playing = usePlayer(player, (s) => s.playing);
  const rate = usePlayer(player, (s) => s.rate);
  const seconds = usePlayer(player, (s) => Math.floor(s.ms / 1000));
  const duration = usePlayer(player, (s) => s.duration_ms);
  const lines = transcript?.utterances ?? [];
  const index = usePlayer(player, (s) => lineAt(lines, s.ms));
  const line = lines[index];
  const ready = url !== null && status !== "missing";

  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== " " || typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      player.toggle();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [player]);

  return (
    <footer className="player" aria-label="播放">
      <IconButton label={playing ? "暫停（空白鍵）" : "播放（空白鍵）"} className="play" disabled={!ready} onClick={() => player.toggle()} data-testid="play">
        {playing ? <Pause size={20} fill="currentColor" /> : <Play size={20} fill="currentColor" />}
      </IconButton>
      <div className="player-main">
        <div className="now-line">
          {!ready ? (
            <span className="quiet">{!online ? "背景服務停止了，暫時不能播放。" : url === null ? "聲音還在準備" : "找不到這場會議的錄音，沒辦法播放。"}</span>
          ) : line ? (
            <button type="button" className="as-text" onClick={props.onShow} disabled={props.showing} title={props.showing ? undefined : "到逐字稿看這一句"}>
              <b>{nameOf(transcript?.speakers ?? [], line.speaker_id)}</b> {line.text}
            </button>
          ) : (
            <span className="quiet">按任何一個時間就從那裡開始播。</span>
          )}
        </div>
        <Track transcript={transcript} minutes={props.minutes} duration={duration} seconds={seconds} disabled={!ready} />
      </div>
      <span className="player-time" data-testid="player-time">
        {clock(seconds * 1000)} / {clock(duration)}
      </span>
      <button
        type="button"
        className="btn btn-quiet rate"
        aria-label={`播放速度 ${rate} 倍`}
        onClick={(e) => openMenu(e.currentTarget, "播放速度", RATES.map((r) => ({ label: `${r} 倍`, checked: r === rate, run: () => player.setRate(r) })))}
      >
        {rate}×
      </button>
    </footer>
  );
}

function Track({ transcript, minutes, duration, seconds, disabled }: { readonly transcript: Transcript | null; readonly minutes: Minutes | null; readonly duration: number; readonly seconds: number; readonly disabled: boolean }) {
  const { player } = useApp();
  const [hover, setHover] = useState<number | null>(null);
  const total = Math.max(1, duration);
  const move = (e: PointerEvent<HTMLElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setHover(Math.min(1, Math.max(0, (e.clientX - box.left) / box.width)));
  };
  const under = hover === null || !transcript ? undefined : transcript.utterances[lineAt(transcript.utterances, hover * total)];
  return (
    <div className="track" onPointerMove={move} onPointerLeave={() => setHover(null)}>
      {transcript && <Ribbon transcript={transcript} total={total} />}
      {minutes?.chapters.slice(1).map((c) => <i key={c.id} className="tick" style={{ left: `${(c.start_ms / total) * 100}%` }} />)}
      <i className="played" style={{ width: `${Math.min(100, ((seconds * 1000) / total) * 100)}%` }} />
      <input
        type="range"
        min={0}
        max={Math.round(total)}
        step={100}
        value={Math.min(seconds * 1000, total)}
        disabled={disabled}
        aria-label="播放位置"
        aria-valuetext={clock(seconds * 1000)}
        onChange={(e) => player.seek(Number(e.target.value))}
        onKeyDown={(e) => {
          const step = { ArrowLeft: -JUMP_MS, ArrowRight: JUMP_MS, PageUp: -12 * JUMP_MS, PageDown: 12 * JUMP_MS }[e.key];
          if (step === undefined) return;
          e.preventDefault();
          player.seek(player.state.get().ms + step);
        }}
      />
      {hover !== null && !disabled && (
        <span className="track-tip" style={{ left: `clamp(3em, ${hover * 100}%, 100% - 3em)` }}>
          {clock(hover * total)}
          {under && ` ${nameOf(transcript?.speakers ?? [], under.speaker_id)}`}
        </span>
      )}
    </div>
  );
}

/** One path for each speaker, however many lines there are. */
export const Ribbon = memo(function Ribbon({ transcript, total }: { readonly transcript: Transcript; readonly total: number }) {
  const { speakers, utterances } = transcript;
  const paths = useMemo(() => [null, ...speakers.map((s) => s.id)].map((id) => ({ id, d: talkPath(utterances, id) })), [speakers, utterances]);
  return (
    <svg className="ribbon" viewBox={`0 0 ${total / 1000} 1`} preserveAspectRatio="none" aria-hidden="true">
      {paths.map(({ id, d }) => d !== "" && <path key={id ?? "none"} d={d} className={`stroke-${slotOf(speakers, id)}`} transform="translate(0 0.5)" />)}
    </svg>
  );
});
