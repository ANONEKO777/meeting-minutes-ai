import type { SpeakerId, Transcript, Utterance } from "../api/types";

export interface SpeakerShare {
  readonly speaker_id: SpeakerId | null;
  readonly ms: number;
  /** Part of all speaking time, 0 to 1. */
  readonly share: number;
  /** How many times this person took the floor. Lines that follow each other are one turn. */
  readonly turns: number;
  readonly longest_ms: number;
}

/** Speaking time of everybody who has a line, the longest first. Lines without a speaker are one row. */
export function speakerShares(t: Transcript): SpeakerShare[] {
  const rows = new Map<SpeakerId | null, { ms: number; turns: number; longest_ms: number }>();
  let previous: SpeakerId | null | undefined;
  let turn = 0;
  let total = 0;
  for (const u of t.utterances) {
    const ms = Math.max(0, u.end_ms - u.start_ms);
    const row = rows.get(u.speaker_id) ?? { ms: 0, turns: 0, longest_ms: 0 };
    const goesOn = previous === u.speaker_id;
    turn = goesOn ? turn + ms : ms;
    rows.set(u.speaker_id, { ms: row.ms + ms, turns: row.turns + (goesOn ? 0 : 1), longest_ms: Math.max(row.longest_ms, turn) });
    previous = u.speaker_id;
    total += ms;
  }
  return [...rows]
    .map(([speaker_id, row]) => ({ speaker_id, ...row, share: total > 0 ? row.ms / total : 0 }))
    .sort((a, b) => b.ms - a.ms);
}

/** One SVG path that marks when `speaker` talks, along x in seconds. Lines under a second apart are joined. */
export function talkPath(lines: readonly Utterance[], speaker: SpeakerId | null): string {
  let d = "";
  let start = -1;
  let end = -1;
  const close = () => {
    if (start >= 0) d += `M${(start / 1000).toFixed(1)} 0H${(end / 1000).toFixed(1)}`;
  };
  for (const u of lines) {
    if (u.speaker_id !== speaker) continue;
    if (start >= 0 && u.start_ms - end < 1000) end = Math.max(end, u.end_ms);
    else {
      close();
      start = u.start_ms;
      end = u.end_ms;
    }
  }
  close();
  return d;
}
