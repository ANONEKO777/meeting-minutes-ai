import { list, number, object, oneOf, orNull, text } from "../api/parse";
import { STEPS, type Step } from "../api/types";

export type JobState =
  | { readonly kind: "queued" }
  | { readonly kind: "running"; readonly step: string; readonly fraction: number; readonly overall: number }
  /** `skipped` names the steps that could not run because something they need is not installed. */
  | { readonly kind: "done"; readonly skipped: readonly string[] }
  | { readonly kind: "failed"; readonly message: string }
  | { readonly kind: "cancelled" };

export const JOB_EVENTS = ["status", "progress", "done", "failed", "cancelled"] as const;
export type JobEvent = (typeof JOB_EVENTS)[number];

const readProgress = object<{ step: string; fraction: number; overall: number }>({
  step: (v) => (typeof v === "string" ? v : ""),
  fraction: number,
  overall: number,
});

const readDone = object<{ skipped: readonly string[] | null }>({ skipped: orNull(list(text)) });
const isRunning = (data: unknown): boolean => typeof data === "object" && data !== null && "status" in data && data.status === "running";

export const UNKNOWN_FAILURE = "處理沒有完成，原因不明。請再試一次。";

function failureMessage(data: unknown): string {
  const o = typeof data === "object" && data !== null ? data : {};
  const inner = "error" in o && typeof o.error === "object" && o.error !== null ? o.error : o;
  return "message" in inner && typeof inner.message === "string" && inner.message !== "" ? inner.message : UNKNOWN_FAILURE;
}

/** The events start over when the stream reconnects, so each one says the whole state by itself. */
export function onJobEvent(state: JobState, event: JobEvent, data: unknown): JobState {
  switch (event) {
    case "status":
      return isRunning(data) ? { kind: "running", step: "", fraction: 0, overall: 0 } : state;
    case "progress":
      return { kind: "running", ...readProgress(data, "progress") };
    case "failed":
      return { kind: "failed", message: failureMessage(data) };
    case "done":
      return { kind: "done", skipped: readDone(data, "done").skipped ?? [] };
    case "cancelled":
      return { kind: event };
  }
}

export const ended = (s: JobState): boolean => s.kind === "done" || s.kind === "failed" || s.kind === "cancelled";

export const STEP_NAMES: Readonly<Record<Step, string>> = {
  audio: "準備聲音",
  vad: "找出有人說話的地方",
  asr: "把聲音寫成文字",
  diarize: "分辨是誰在說話",
  merge: "把文字和說話者對起來",
  minutes: "整理會議紀錄",
};

const readStep = oneOf(STEPS);
export function stepOf(name: string): Step | null {
  try {
    return readStep(name, "step");
  } catch {
    return null;
  }
}
