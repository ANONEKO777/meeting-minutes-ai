import type { Speaker, SpeakerId } from "../api/types";

const two = (n: number) => String(n).padStart(2, "0");

/** 4:07, or 1:04:07 from one hour on. */
export function clock(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600);
  const m = Math.floor(s / 60) % 60;
  return h > 0 ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
}

/** 3 小時 5 分, 45 分, 20 秒. */
export function span(ms: number): string {
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} 秒`;
  const min = Math.round(s / 60);
  if (min < 60) return `${min} 分`;
  return min % 60 === 0 ? `${Math.floor(min / 60)} 小時` : `${Math.floor(min / 60)} 小時 ${min % 60} 分`;
}

export function bytes(n: number): string {
  return n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;
}

/** Memory is sold in powers of two, so 16 GB of it is not 17.2. */
export const memory = (n: number): string => `${Math.round(n / 2 ** 30)} GB`;

const DAY = 86_400_000;
const dayStart = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

export function when(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const time = `${two(d.getHours())}:${two(d.getMinutes())}`;
  const days = Math.round((dayStart(now) - dayStart(d)) / DAY);
  if (days === 0) return `今天 ${time}`;
  if (days === 1) return `昨天 ${time}`;
  const date = `${d.getMonth() + 1}/${d.getDate()}（${"日一二三四五六"[d.getDay()]}）${time}`;
  return d.getFullYear() === now.getFullYear() ? date : `${d.getFullYear()}/${date}`;
}

export const percent = (share: number): string => (share > 0 && share < 0.01 ? "不到 1%" : `${Math.round(share * 100)}%`);

export const UNKNOWN_SPEAKER = "未指定";

export const speakerName = (s: Speaker): string => s.name ?? s.label;

export function nameOf(speakers: readonly Speaker[], id: SpeakerId | null): string {
  const s = speakers.find((s) => s.id === id);
  return s ? speakerName(s) : UNKNOWN_SPEAKER;
}

/** The colour slot of a speaker follows the order in the transcript, so it survives a rename. -1 has no colour. */
export function slotOf(speakers: readonly Speaker[], id: SpeakerId | null): number {
  const i = speakers.findIndex((s) => s.id === id);
  return i < 0 || i > 7 ? -1 : i;
}

/** A title as a file name that Windows, macOS and Linux all accept. */
export function fileName(title: string, ending: string): string {
  const safe = title.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").replace(/[. ]+$/, "").trim();
  return `${safe || "會議紀錄"}.${ending}`;
}

export const titleFromPath = (path: string): string => (path.split(/[\\/]/).pop() ?? path).replace(/\.[^.]+$/, "");
