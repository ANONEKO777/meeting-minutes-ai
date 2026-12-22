import type { LiveCaption } from "../api/types";

/** Puts a caption in its place: over the earlier version with the same id, or by its start time. A finished one without words takes its draft away, because the draft turned out not to be speech. */
export function putCaption(captions: readonly LiveCaption[], next: LiveCaption): readonly LiveCaption[] {
  const at = captions.findLastIndex((c) => c.id === next.id);
  const empty = next.final && next.text === "";
  if (at >= 0) {
    if (empty) return captions.toSpliced(at, 1);
    // A stream that starts again replays old drafts, and a draft never replaces a finished line.
    if (captions[at]?.final && !next.final) return captions;
    return captions.with(at, next);
  }
  if (empty) return captions;
  const before = captions.findLastIndex((c) => c.start_ms <= next.start_ms);
  return captions.toSpliced(before + 1, 0, next);
}
