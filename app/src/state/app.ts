import { createContext, useContext, useSyncExternalStore } from "react";
import type { Api } from "../api/client";
import type { Setup } from "../api/setup";
import type { MeetingId } from "../api/types";
import { readMeetingId } from "../api/types";
import type { Jobs } from "./jobs";
import type { Names } from "./names";
import type { Player } from "./player";
import type { Recorder } from "./recorder";

export type View = { readonly kind: "home" | "record" | "settings" | "setup" } | { readonly kind: "meeting"; readonly id: MeetingId };

/** The view is in the address, so Back works and a reload stays where it was. */
export const hashOf = (v: View): string => (v.kind === "meeting" ? `#/meeting/${v.id}` : v.kind === "home" ? "#/" : `#/${v.kind}`);

export function viewOf(hash: string): View {
  const [, kind, id] = hash.split("/");
  if (kind === "meeting" && id) return { kind, id: readMeetingId(id, "address") };
  return { kind: kind === "record" || kind === "settings" || kind === "setup" ? kind : "home" };
}

export const go = (v: View): void => {
  window.location.hash = hashOf(v);
};

const onHash = (tell: () => void) => {
  window.addEventListener("hashchange", tell);
  return () => window.removeEventListener("hashchange", tell);
};
export const useHash = (): string => useSyncExternalStore(onHash, () => window.location.hash);

export interface Toast {
  readonly text: string;
  readonly tone: "note" | "bad";
  readonly action?: { readonly label: string; readonly run: () => void };
  /** Until it is closed, for a change that takes a while to look over. */
  readonly stays?: boolean;
}

export interface AppContext {
  readonly api: Api;
  /** False while the backend is stopped. Nothing can be changed then. */
  readonly online: boolean;
  readonly player: Player;
  readonly jobs: Jobs;
  readonly recorder: Recorder;
  readonly names: Names;
  readonly toast: (t: Toast) => void;
  /** Shows what went wrong. */
  readonly fail: (e: unknown) => void;
  readonly setup: Setup | null;
  readonly reloadSetup: () => Promise<void>;
  /** Changes when a job ended, so lists read again. */
  readonly tick: number;
}

const Context = createContext<AppContext | null>(null);
export const AppProvider = Context.Provider;
export function useApp(): AppContext {
  const app = useContext(Context);
  if (!app) throw new Error("useApp outside AppProvider");
  return app;
}
