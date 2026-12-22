import { Api, messageOf } from "../api/client";
import { backendInfo } from "../api/shell";
import { Store } from "./store";

export type Connection =
  /** `problem` is the shell's reason when it could not start the backend. */
  | { readonly kind: "starting"; readonly slow: boolean; readonly problem: string | null }
  | { readonly kind: "ready"; readonly api: Api }
  /** It answered before and does not now. `api` still works for reading what is already known. */
  | { readonly kind: "stopped"; readonly api: Api };

const SLOW_MS = 20_000;
const STARTING_EVERY_MS = 500;
const WATCH_EVERY_MS = 5000;
const AGAIN_EVERY_MS = 2000;
/** One late answer is normal while a model takes the processor. */
const MISSES = 2;

/** Finds the backend, watches it, and finds it again after it stopped, also when it comes back on another port. */
export function watchConnection(store: Store<Connection>): () => void {
  let timer = 0;
  let alive = true;
  let misses = 0;
  const began = Date.now();
  const next = (ms: number) => {
    window.clearTimeout(timer);
    if (alive) timer = window.setTimeout(() => void look(), ms);
  };

  const look = async () => {
    const now = store.get();
    try {
      const backend = await backendInfo().catch((e: unknown) => {
        if (now.kind === "starting") store.set({ ...now, problem: messageOf(e) });
        throw e;
      });
      if (!backend) throw new Error("no backend");
      const same = now.kind !== "starting" && now.api.backend.port === backend.port && now.api.backend.token === backend.token;
      const api = same && now.kind === "ready" ? now.api : new Api(backend, () => next(0));
      await api.health();
      misses = 0;
      if (now.kind !== "ready" || now.api !== api) store.set({ kind: "ready", api });
      next(WATCH_EVERY_MS);
    } catch {
      misses += 1;
      if (now.kind === "starting") {
        const seen = store.get();
        if (seen.kind === "starting" && !seen.slow && Date.now() - began > SLOW_MS) store.set({ ...seen, slow: true });
        next(seen.kind === "starting" && seen.problem !== null ? AGAIN_EVERY_MS : STARTING_EVERY_MS);
      } else {
        if (now.kind === "ready" && misses >= MISSES) store.set({ kind: "stopped", api: now.api });
        next(misses >= MISSES ? AGAIN_EVERY_MS : 300);
      }
    }
  };
  void look();
  return () => {
    alive = false;
    window.clearTimeout(timer);
  };
}
