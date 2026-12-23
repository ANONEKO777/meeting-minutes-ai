import { type Read, list, number, object, orNull, text } from "./parse";
import {
  type ExportFormat,
  type JobId,
  type Meeting,
  type MeetingDetail,
  type MeetingId,
  type Minutes,
  type SpeakerId,
  type Step,
  type Utterance,
  type UtteranceId,
  readDetail,
  readJobId,
  readMeeting,
} from "./types";
import type { Rewording } from "../logic/correct";
import { type Setup, readSetup } from "./setup";

export interface Backend {
  readonly port: number;
  readonly token: string;
}

/** A failure to show: `message` is Traditional Chinese, from the backend or from here. */
export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

/** The backend gave no answer at all, so it has probably stopped. */
export const NO_ANSWER = "no_answer";

export const messageOf = (e: unknown): string =>
  e instanceof ApiError ? e.message : typeof e === "string" && e !== "" ? e : "發生沒有預期到的問題。請再試一次。";

const readTerms = object({ terms: list(text) });
const readError = object({ error: object({ code: text, message: text }) });

async function errorOf(res: Response): Promise<ApiError> {
  const fallback = new ApiError(`http_${res.status}`, `背景服務回覆了錯誤（${res.status}）。請再試一次。`);
  try {
    const { error } = readError(await res.json(), "error");
    return new ApiError(error.code, error.message);
  } catch {
    return fallback;
  }
}

type Method = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
const REQUEST_LIMIT_MS = 60_000;
const LIVE_LIMIT_MS = 180_000;

export class Api {
  private readonly base: string;
  constructor(
    readonly backend: Backend,
    private readonly onNoAnswer: () => void,
  ) {
    this.base = `http://127.0.0.1:${backend.port}`;
  }

  private async send(method: Method, path: string, body?: object, limitMs = REQUEST_LIMIT_MS): Promise<Response> {
    const res = await fetch(this.base + path, {
      method,
      headers: { authorization: `Bearer ${this.backend.token}`, ...(body ? { "content-type": "application/json" } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
      signal: AbortSignal.timeout(limitMs),
    }).catch(() => {
      this.onNoAnswer();
      throw new ApiError(NO_ANSWER, "背景服務沒有回應，這個動作沒有完成。");
    });
    if (!res.ok) throw await errorOf(res);
    return res;
  }

  private async get<T>(path: string, read: Read<T>): Promise<T> {
    return read(await (await this.send("GET", path)).json(), path);
  }

  private async post<T>(path: string, body: object, read: Read<T>): Promise<T> {
    return read(await (await this.send("POST", path, body)).json(), path);
  }

  private address(path: string): string {
    return `${this.base}${path}?token=${encodeURIComponent(this.backend.token)}`;
  }

  async health(): Promise<void> {
    const res = await fetch(`${this.base}/api/health`, { headers: { authorization: `Bearer ${this.backend.token}` }, signal: AbortSignal.timeout(5000) });
    if (!res.ok) throw new Error(String(res.status));
  }

  meetings = async (): Promise<readonly Meeting[]> => (await this.get("/api/meetings", object({ meetings: list(readMeeting) }))).meetings;
  meeting = (id: MeetingId): Promise<MeetingDetail> => this.get(`/api/meetings/${id}`, readDetail);
  importFile = (file: { readonly path: string; readonly title?: string; readonly speaker_count?: number }): Promise<Meeting> => this.post("/api/meetings/import", file, readMeeting);
  record = (title: string | null) => this.post("/api/meetings/record", title === null ? {} : { title }, object({ meeting: readMeeting, folder: text }));
  recorded = (id: MeetingId): Promise<Meeting> => this.post(`/api/meetings/${id}/recorded`, {}, readMeeting);
  process = async (id: MeetingId, from_step?: Step): Promise<JobId> =>
    (await this.post(`/api/meetings/${id}/process`, from_step ? { from_step } : {}, object({ job_id: readJobId }))).job_id;

  async change(id: MeetingId, change: { readonly title?: string; readonly speaker_count?: number | null }): Promise<void> {
    await this.send("PATCH", `/api/meetings/${id}`, change);
  }
  async remove(id: MeetingId): Promise<void> {
    await this.send("DELETE", `/api/meetings/${id}`);
  }
  async renameSpeaker(id: MeetingId, speaker: SpeakerId, name: string): Promise<void> {
    await this.send("PATCH", `/api/meetings/${id}/speakers/${speaker}`, { name: name === "" ? null : name });
  }
  async mergeSpeakers(id: MeetingId, from: SpeakerId, into: SpeakerId): Promise<void> {
    await this.send("POST", `/api/meetings/${id}/speakers/merge`, { from, into });
  }
  async editLine(id: MeetingId, line: UtteranceId, change: Partial<Pick<Utterance, "text" | "speaker_id">>): Promise<void> {
    await this.send("PATCH", `/api/meetings/${id}/utterances/${line}`, change);
  }
  async splitLine(id: MeetingId, line: UtteranceId, at: number, new_id: UtteranceId): Promise<void> {
    await this.send("POST", `/api/meetings/${id}/utterances/${line}/split`, { at, new_id });
  }
  async joinLines(id: MeetingId, line: UtteranceId, next_id: UtteranceId): Promise<void> {
    await this.send("POST", `/api/meetings/${id}/utterances/${line}/join`, { next_id });
  }
  async saveMinutes(id: MeetingId, minutes: Minutes): Promise<void> {
    await this.send("PUT", `/api/meetings/${id}/minutes`, minutes);
  }
  async reword(id: MeetingId, change: Rewording): Promise<void> {
    await this.send("PUT", `/api/meetings/${id}/wording`, { lines: change.lines, minutes: change.minutes });
  }
  async exportAs(id: MeetingId, format: ExportFormat): Promise<Uint8Array> {
    return new Uint8Array(await (await this.send("GET", `/api/meetings/${id}/export?format=${format}`)).arrayBuffer());
  }
  async cancelJob(id: JobId): Promise<void> {
    await this.send("POST", `/api/jobs/${id}/cancel`, {});
  }
  async live(id: MeetingId, what: "start" | "stop"): Promise<void> {
    // Starting answers once the model is loaded, and stopping once the last words are written.
    await this.send("POST", `/api/live/${id}/${what}`, {}, LIVE_LIMIT_MS);
  }

  terms = async (): Promise<readonly string[]> => (await this.get("/api/terms", readTerms)).terms;
  /** Takes names as they were typed or pasted, and answers with the list that is kept. */
  saveTerms = async (written: readonly string[]): Promise<readonly string[]> => readTerms(await (await this.send("PUT", "/api/terms", { terms: written })).json(), "/api/terms").terms;

  setup = (): Promise<Setup> => this.get("/api/setup", readSetup);
  download = async (ids: readonly string[]): Promise<JobId> => (await this.post("/api/setup/downloads", { ids }, object({ job_id: readJobId }))).job_id;

  audioUrl = (id: MeetingId): string => this.address(`/api/meetings/${id}/audio`);
  jobEvents = (id: JobId): EventSource => new EventSource(this.address(`/api/jobs/${id}/events`));
  liveEvents = (id: MeetingId): EventSource => new EventSource(this.address(`/api/live/${id}/events`));
}

export const readBackend: Read<Backend | null> = orNull(object<Backend>({ port: number, token: text }));
