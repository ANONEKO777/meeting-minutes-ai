import type { CaptureNotice, TrackName } from "../api/shell";

export type Source =
  | { readonly kind: "waiting" }
  /** `told` is when the person should hear about this device, or null when it is simply the one that was chosen. */
  | { readonly kind: "live"; readonly device: string; readonly told: number | null }
  | { readonly kind: "lost" };

/** Where the sound of a recording comes from now. */
export interface Sound {
  readonly sources: Readonly<Record<TrackName, Source>>;
  readonly slept: { readonly ms: number; readonly told: number } | null;
}

/** The names that were chosen, null for a track where any device is right. */
export type Chosen = Readonly<Record<TrackName, string | null>>;

export const NO_SOUND: Sound = { sources: { mic: { kind: "waiting" }, system: { kind: "waiting" } }, slept: null };

export function hear(sound: Sound, notice: CaptureNotice, chosen: Chosen, now: number): Sound {
  const put = (track: TrackName, source: Source): Sound => ({ ...sound, sources: { ...sound.sources, [track]: source } });
  switch (notice.kind) {
    case "lost":
      return put(notice.track, { kind: "lost" });
    case "connected": {
      const { track, name } = notice;
      const expected = sound.sources[track].kind === "waiting" && (chosen[track] === null || chosen[track] === name);
      return put(track, { kind: "live", device: name, told: expected ? null : now });
    }
    case "interrupted":
      return { ...sound, slept: { ms: notice.ms, told: now } };
  }
}
