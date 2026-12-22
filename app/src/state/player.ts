import { Store, useStorePart } from "./store";

export interface PlayerState {
  readonly url: string | null;
  readonly ms: number;
  readonly duration_ms: number;
  readonly playing: boolean;
  readonly status: "loading" | "ready" | "missing";
  readonly rate: number;
  /** Counts the jumps, so a view knows to look at the new place. */
  readonly jumps: number;
}

const START: PlayerState = { url: null, ms: 0, duration_ms: 0, playing: false, status: "loading", rate: 1, jumps: 0 };
export const RATES = [1, 1.25, 1.5, 2] as const;

export class Player {
  readonly state = new Store<PlayerState>(START);
  private readonly audio = new Audio();
  /** The newest place asked for, until the sound is there. */
  private wanted: number | null = null;
  /** The place the element is on its way to. WebKit reports old places when a second jump starts before the first ends, so there is only ever one. */
  private going: number | null = null;

  constructor() {
    const a = this.audio;
    a.preload = "metadata";
    a.addEventListener("loadedmetadata", () => {
      this.go();
      this.put({ status: "ready", duration_ms: a.duration * 1000 });
    });
    a.addEventListener("error", () => this.put({ status: "missing", playing: false }));
    for (const event of ["play", "playing", "pause", "ended"] as const) a.addEventListener(event, () => this.put({ playing: !a.paused && !a.ended }));
    a.addEventListener("seeked", () => {
      if (this.wanted === this.going) this.wanted = null;
      this.going = null;
      this.go();
      this.follow();
    });
    a.addEventListener("timeupdate", () => this.follow());
  }

  private go(): void {
    if (this.wanted === null || this.going !== null || this.audio.readyState < 1) return;
    this.going = this.wanted;
    this.audio.currentTime = this.wanted / 1000;
  }

  private follow(): void {
    if (this.wanted === null) this.put({ ms: this.audio.currentTime * 1000 });
  }

  private put(change: Partial<PlayerState>): void {
    this.state.set({ ...this.state.get(), ...change });
  }

  open(url: string | null, duration_ms: number): void {
    if (this.state.get().url === url && this.state.get().status !== "missing") return;
    this.audio.pause();
    this.wanted = null;
    this.going = null;
    this.state.set({ ...START, url, duration_ms, rate: this.state.get().rate });
    if (url === null) this.audio.removeAttribute("src");
    else this.audio.src = url;
    this.audio.load();
    this.audio.playbackRate = this.state.get().rate;
  }

  seek(ms: number): void {
    const at = Math.min(Math.max(0, ms), this.state.get().duration_ms || ms);
    this.wanted = at;
    this.go();
    this.put({ ms: at, jumps: this.state.get().jumps + 1 });
  }

  play(ms?: number): void {
    if (this.state.get().status === "missing") return;
    if (ms !== undefined) this.seek(ms);
    // `play` rejects when another jump interrupts it, and the `error` event tells about a bad file.
    this.audio.play().catch(() => undefined);
  }

  toggle(): void {
    if (this.audio.paused) this.play();
    else this.audio.pause();
  }

  pause(): void {
    this.audio.pause();
  }

  setRate(rate: number): void {
    this.audio.playbackRate = rate;
    this.put({ rate });
  }
}

export const usePlayer = <P>(player: Player, pick: (state: PlayerState) => P): P => useStorePart(player.state, pick);
