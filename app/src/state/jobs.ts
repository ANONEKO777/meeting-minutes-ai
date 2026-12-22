import type { Api } from "../api/client";
import type { JobId } from "../api/types";
import { JOB_EVENTS, type JobEvent, type JobState, ended, onJobEvent } from "../logic/job";
import { Store } from "./store";

const QUEUED: JobState = { kind: "queued" };
const json = (s: string): unknown => {
  try {
    return JSON.parse(s);
  } catch {
    return null;
  }
};

/** A web view opens six connections to one address. Playback, captions and requests need the others. */
const MAX_STREAMS = 3;

/**
 * Follows jobs, one stream for each however many screens look at it. `key` is what the job belongs to. The backend
 * runs one job at a time in the order it got them, so jobs past the first few wait here and show as queued.
 */
export class Jobs {
  readonly states = new Store<Readonly<Record<string, JobState>>>({});
  private readonly streams = new Map<string, { readonly job: JobId; readonly api: Api; readonly source: EventSource }>();
  private waiting: { readonly api: Api; readonly key: string; readonly job: JobId }[] = [];
  /** Told the key when a job of it ends. */
  onEnd: (key: string, state: JobState) => void = () => undefined;

  follow(api: Api, key: string, job: JobId): void {
    const open = this.streams.get(key);
    if (open?.job === job && open.api === api) return;
    this.waiting = this.waiting.filter((w) => w.key !== key);
    if (!open && this.streams.size >= MAX_STREAMS) {
      this.waiting.push({ api, key, job });
      this.put(key, QUEUED);
      return;
    }
    open?.source.close();
    const source = api.jobEvents(job);
    this.streams.set(key, { job, api, source });
    if (open?.job !== job) this.put(key, QUEUED);
    const take = (event: JobEvent) => (message: MessageEvent<string>) => {
      const state = onJobEvent(this.states.get()[key] ?? QUEUED, event, json(message.data));
      this.put(key, state);
      if (!ended(state)) return;
      this.close(key);
      this.onEnd(key, state);
    };
    for (const event of JOB_EVENTS) source.addEventListener(event, take(event));
  }

  private close(key: string): void {
    this.streams.get(key)?.source.close();
    this.streams.delete(key);
    const next = this.waiting.shift();
    if (next) this.follow(next.api, next.key, next.job);
  }

  private put(key: string, state: JobState): void {
    this.states.set({ ...this.states.get(), [key]: state });
  }

  forget(key: string): void {
    this.waiting = this.waiting.filter((w) => w.key !== key);
    this.close(key);
    const { [key]: _, ...rest } = this.states.get();
    this.states.set(rest);
  }
}

export const DOWNLOADS = "downloads";
