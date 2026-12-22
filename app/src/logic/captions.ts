import type { LiveCaption } from "../api/types";

/** Puts a caption in its place: over the earlier version with the same id, or by its start time. */
export function putCaption(captions: readonly LiveCaption[], next: LiveCaption): readonly LiveCaption[] {
  const at = captions.findLastIndex((c) => c.id === next.id);
  if (at >= 0) {
    // A stream that starts again replays old drafts, and a draft never replaces a finished line.
    if (captions[at]?.final && !next.final) return captions;
    return captions.with(at, next);
  }
  const before = captions.findLastIndex((c) => c.start_ms <= next.start_ms);
  return captions.toSpliced(before + 1, 0, next);
}
