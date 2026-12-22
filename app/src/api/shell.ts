/** The commands the desktop shell gives the window (docs/SPEC.md section 6), parsed. */
import { invoke } from "@tauri-apps/api/core";
import { type UnlistenFn, listen } from "@tauri-apps/api/event";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { ApiError, type Backend, readBackend } from "./client";
import { type Read, fields, flag, list, number, object, oneOf, orNull, text } from "./parse";

export interface Named {
  readonly id: string;
  readonly name: string;
}

/**
 * Whether one kind of sound can be recorded now, as the capture crate says it. `permission_needed`: the system asks
 * the person when recording starts. `permission_refused`: only the system's settings can change it.
 */
const ACCESS = ["granted", "permission_needed", "permission_refused", "unsupported"] as const;
export type Access = (typeof ACCESS)[number];

export interface AppSource extends Named {
  readonly playing: boolean;
}

export interface CaptureSources {
  readonly microphones: readonly Named[];
  readonly outputs: readonly Named[];
  readonly apps: readonly AppSource[];
  readonly microphone_access: Access;
  readonly output_access: Access;
  readonly app_access: Access;
}

export type SystemSource = { readonly kind: "output" | "app"; readonly id: string };

/** The id of whichever device the system uses now. */
export const DEFAULT_DEVICE = "default";

export interface CaptureRequest {
  readonly folder: string;
  readonly microphone: string | null;
  readonly system: SystemSource | null;
}

export interface Levels {
  readonly mic: number;
  readonly system: number;
}

const named = list(object<Named>({ id: text, name: text }));
const access = oneOf(ACCESS);
const readSources = object<CaptureSources>({
  microphones: named,
  outputs: named,
  apps: list(object<AppSource>({ id: text, name: text, playing: flag })),
  microphone_access: access,
  output_access: access,
  app_access: access,
});

/** A command that fails says why in Traditional Chinese, as a string or as `{code, message}`. */
const readFailure = object({ code: text, message: text });
function failure(e: unknown): ApiError {
  if (typeof e === "string") return new ApiError("shell", e);
  try {
    const { code, message } = readFailure(e, "failure");
    return new ApiError(code, message);
  } catch {
    return new ApiError("shell", "這個動作沒有完成。請再試一次；如果還是不行，請重新開啟 App。");
  }
}

async function command<T>(name: string, read: Read<T>, args?: Record<string, unknown>): Promise<T> {
  const value = await invoke<unknown>(name, args).catch((e: unknown) => {
    throw failure(e);
  });
  return read(value, name);
}

const nothing: Read<void> = () => undefined;

export const backendInfo = (): Promise<Backend | null> => command("backend_info", readBackend);
export const pickAudioFile = (): Promise<string | null> => command("pick_audio_file", orNull(text));
/** Resolves to false when the person closed the dialog. */
export const saveFileAs = async (suggested_name: string, bytes: Uint8Array): Promise<boolean> =>
  (await command("save_file_as", (v) => v, { suggested_name, bytes })) !== null;
export const listCaptureSources = (): Promise<CaptureSources> => command("list_capture_sources", readSources);
/** The recording that is on, which goes on when the page is loaded again. */
export const captureStatus = () => command("capture_status", orNull(object({ folder: text, elapsed_ms: number, microphone: flag, system: flag })));
export const startCapture = (request: CaptureRequest): Promise<void> => command("start_capture", nothing, { ...request });
/** `problem` says why the recording is shorter than it should be. What was written until then is kept. */
export const stopCapture = () => command("stop_capture", object({ duration_ms: number, dropped_ms: number, problem: orNull(readFailure) }));
/** Opens the folder of the meetings and models in the system's file manager. */
export const openDataFolder = (): Promise<void> => command("open_data_folder", nothing);

const readLevels = object<Levels>({ mic: number, system: number });
export const onLevels = (use: (levels: Levels) => void): Promise<UnlistenFn> =>
  listen<unknown>("capture_levels", (e) => use(readLevels(e.payload, "capture_levels")));

export type TrackName = keyof Levels;
/** The recording goes on in all three cases. `interrupted` means the computer slept or stood still. */
export type CaptureNotice =
  | { readonly kind: "lost"; readonly track: TrackName }
  | { readonly kind: "connected"; readonly track: TrackName; readonly name: string }
  | { readonly kind: "interrupted"; readonly ms: number };

const track = oneOf<TrackName>(["mic", "system"]);
export const readNotice: Read<CaptureNotice> = (v, at) => {
  const o = fields(v, at);
  const kind = oneOf(["lost", "connected", "interrupted"])(o.kind, `${at}.kind`);
  switch (kind) {
    case "lost":
      return { kind, track: track(o.track, `${at}.track`) };
    case "connected":
      return { kind, track: track(o.track, `${at}.track`), name: text(o.name, `${at}.name`) };
    case "interrupted":
      return { kind, ms: number(o.ms, `${at}.ms`) };
  }
};
export const onCaptureNotice = (use: (notice: CaptureNotice) => void): Promise<UnlistenFn> =>
  listen<unknown>("capture_notice", (e) => use(readNotice(e.payload, "capture_notice")));

/** The recording cannot go on, for example because the disk is full. It must still be stopped. */
export const onCaptureFailed = (use: (problem: ApiError) => void): Promise<UnlistenFn> => listen<unknown>("capture_failed", (e) => use(failure(e.payload)));

export const onFileDrop = (use: { readonly over: (over: boolean) => void; readonly drop: (paths: readonly string[]) => void }): Promise<UnlistenFn> =>
  getCurrentWebview().onDragDropEvent(({ payload }) => {
    use.over(payload.type === "enter" || payload.type === "over");
    if (payload.type === "drop") use.drop(payload.paths);
  });

export type UpdateAnswer =
  /** `notConfigured`: this build has no key to check an update with. */
  | { readonly state: "upToDate" | "notConfigured"; readonly current: string }
  | { readonly state: "available"; readonly current: string; readonly version: string; readonly notes: string | null };

const readUpdate: Read<UpdateAnswer> = (v, at) => {
  const { state } = object({ state: oneOf(["upToDate", "notConfigured", "available"]) })(v, at);
  return state === "available"
    ? { state, ...object({ current: text, version: text, notes: orNull(text) })(v, at) }
    : { state, ...object({ current: text })(v, at) };
};
export const updateCheck = (): Promise<UpdateAnswer> => command("update_check", readUpdate);
/** Downloads and installs what `updateCheck` found. The app starts again when it worked, so only a failure comes back. */
export const updateInstall = (): Promise<void> => command("update_install", nothing);
