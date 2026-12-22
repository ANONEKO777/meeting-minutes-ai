import { type Api, ApiError, messageOf } from "../api/client";
import { type CaptureRequest, captureStatus, onCaptureFailed, onCaptureNotice, startCapture, stopCapture } from "../api/shell";
import { type LiveCaption, type Meeting, type MeetingId, readCaption, readMeetingId } from "../api/types";
import { putCaption } from "../logic/captions";
import { type Chosen, NO_SOUND, type Sound, hear } from "../logic/sound";
import { Store } from "./store";

/** How long a start or stop may hold the shell, which then cannot say yet whether a recording is on. */
const STARTING_MS = 3000;

export type LiveState = "on" | "off" | "failed";

export type Recording =
  | { readonly kind: "idle" }
  | { readonly kind: "starting" }
  | {
      readonly kind: "recording" | "stopping";
      readonly meeting: Meeting;
      /** `Date.now()` at the first sample, near enough for the clock on the screen. */
      readonly began: number;
      readonly microphone: boolean;
      readonly system: boolean;
      readonly live: LiveState;
      readonly live_problem: string;
      /** Set when the shell could not go on. What it wrote until then is safe. */
      readonly failed: { readonly at: number; readonly message: string } | null;
    };

export type StopResult = { readonly meeting: MeetingId; readonly problem: string | null };

/**
 * One recording at a time. The shell writes the sound by itself, so a stopped backend costs the captions and
 * never the recording.
 */
export class Recorder {
  readonly state = new Store<Recording>({ kind: "idle" });
  readonly captions = new Store<{ readonly meeting: MeetingId | null; readonly list: readonly LiveCaption[] }>({ meeting: null, list: [] });
  /** Apart from `state`, because the first devices are named before the start is confirmed. */
  readonly sound = new Store<Sound>(NO_SOUND);
  private chosen: Chosen = { mic: null, system: null };
  private stream: EventSource | null = null;
  private api: Api | null = null;

  constructor() {
    void onCaptureNotice((notice) => this.sound.set(hear(this.sound.get(), notice, this.chosen, Date.now())));
    void onCaptureFailed(({ message }) => {
      const now = this.state.get();
      if (now.kind === "recording" && !now.failed) this.state.set({ ...now, failed: { at: Date.now(), message } });
    });
  }

  /** Called with the backend each time it is found. After a restart the captions start again. */
  use(api: Api): void {
    const again = this.api !== null && this.api !== api;
    this.api = api;
    if (again && this.state.get().kind === "recording") void this.startLive();
    if (!again) void this.find(api).catch(() => undefined);
  }

  /** Takes up a recording that was on before the page was loaded. */
  private async find(api: Api): Promise<void> {
    const on = await captureStatus().catch(async (e: unknown) => {
      if (!(e instanceof ApiError) || e.code !== "capture.changing") throw e;
      await new Promise((resolve) => window.setTimeout(resolve, STARTING_MS));
      return captureStatus();
    });
    if (!on || this.state.get().kind !== "idle") return;
    const { meeting } = await api.meeting(readMeetingId(on.folder.split(/[\\/]/).at(-1), "capture_status.folder"));
    await this.follow(meeting, Date.now() - on.elapsed_ms, on);
  }

  private async follow(meeting: Meeting, began: number, tracks: { readonly microphone: boolean; readonly system: boolean }): Promise<void> {
    this.captions.set({ meeting: meeting.id, list: [] });
    this.state.set({ kind: "recording", meeting, began, microphone: tracks.microphone, system: tracks.system, live: "off", live_problem: "", failed: null });
    await this.startLive();
  }

  async start(request: Omit<CaptureRequest, "folder">, chosen: Chosen, title: string | null): Promise<void> {
    const { api } = this;
    if (!api || this.state.get().kind !== "idle") return;
    this.state.set({ kind: "starting" });
    this.chosen = chosen;
    this.sound.set(NO_SOUND);
    let meeting: Meeting | null = null;
    try {
      const made = await api.record(title);
      meeting = made.meeting;
      await startCapture({ ...request, folder: made.folder });
    } catch (e) {
      if (meeting) await api.remove(meeting.id).catch(() => undefined);
      this.state.set({ kind: "idle" });
      throw e;
    }
    await this.follow(meeting, Date.now(), { microphone: request.microphone !== null, system: request.system !== null });
  }

  private live(live: LiveState, live_problem = ""): void {
    const now = this.state.get();
    if (now.kind === "recording" || now.kind === "stopping") this.state.set({ ...now, live, live_problem });
  }

  async startLive(): Promise<void> {
    const now = this.state.get();
    const { api } = this;
    if (now.kind !== "recording" || !api) return;
    const { id } = now.meeting;
    this.stream?.close();
    try {
      await api.live(id, "start");
    } catch (e) {
      this.live("failed", messageOf(e));
      return;
    }
    if (this.state.get().kind !== "recording") return;
    this.live("on");
    this.stream = api.liveEvents(id);
    this.stream.addEventListener("caption", (e: MessageEvent<string>) => {
      const { meeting, list } = this.captions.get();
      if (meeting === id) this.captions.set({ meeting, list: putCaption(list, readCaption(JSON.parse(e.data), "caption")) });
    });
    this.stream.addEventListener("done", () => this.stream?.close());
    this.stream.addEventListener("failed", (e) => {
      this.stream?.close();
      this.live("failed", messageOf(liveFailure(e)));
    });
  }

  /** Stops, and starts the full processing. `problem` says what the person must still do, when the sound is safe but the rest was not possible. */
  async stop(online: boolean): Promise<StopResult | null> {
    const now = this.state.get();
    const { api } = this;
    if (now.kind !== "recording" || !api) return null;
    const { id } = now.meeting;
    this.state.set({ ...now, kind: "stopping" });
    let cut: string | null = null;
    try {
      cut = (await stopCapture()).problem?.message ?? null;
    } catch (e) {
      this.state.set({ ...now, kind: "recording" });
      throw e;
    }
    let problem = cut;
    if (!online) problem = "錄音已經存好。背景服務恢復之後，在會議清單按「開始整理」。";
    else try {
      // Also when the captions never came: a model that still loads would keep the processing waiting.
      await api.live(id, "stop").catch(() => undefined);
      await api.recorded(id);
      await api.process(id);
    } catch (e) {
      problem = `錄音已經存好，但還沒開始整理：${messageOf(e)}`;
    }
    this.stream?.close();
    this.stream = null;
    this.state.set({ kind: "idle" });
    return { meeting: id, problem };
  }
}

function liveFailure(e: Event): unknown {
  if (!(e instanceof MessageEvent) || typeof e.data !== "string") return null;
  try {
    const data: unknown = JSON.parse(e.data);
    return typeof data === "object" && data !== null && "message" in data ? data.message : null;
  } catch {
    return null;
  }
}
