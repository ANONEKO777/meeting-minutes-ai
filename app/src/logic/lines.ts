import type { Utterance } from "../api/types";

/**
 * The index of the line that is being said at `ms`: the last one that has started. A pause keeps the
 * line before it, so the mark does not blink. -1 before the first line. `lines` is in order of `start_ms`.
 */
export function lineAt(lines: readonly Pick<Utterance, "start_ms">[], ms: number): number {
  let low = 0;
  let high = lines.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if ((lines[mid]?.start_ms ?? Infinity) <= ms) low = mid + 1;
    else high = mid;
  }
  return low - 1;
}

export interface Next {
  readonly line: Utterance;
  /** How many lines of the other side began in the silence between the two. */
  readonly passed: number;
}

/** The line that `lines[i]` can be joined with: the next one of its track, because a word of the other side may stand between the halves of a cut. */
export function nextOf(lines: readonly Utterance[], i: number): Next | null {
  const from = lines[i];
  const to = from ? lines.findIndex((l, k) => k > i && l.track === from.track) : -1;
  const line = lines[to];
  if (!from || !line) return null;
  return { line, passed: lines.slice(i + 1, to).filter((l) => l.start_ms >= from.end_ms).length };
}

const fold = (s: string) => s.normalize("NFKC").toLowerCase();

/** The indexes of the lines that hold `query`, ignoring case and full or half width. */
export function findLines(lines: readonly Pick<Utterance, "text">[], query: string): number[] {
  const q = fold(query.trim());
  if (q === "") return [];
  return lines.flatMap((line, i) => (fold(line.text).includes(q) ? [i] : []));
}

export interface Piece {
  readonly text: string;
  readonly hit: boolean;
}

/** Cuts `text` into the parts that match `query` and the parts between them. */
export function pieces(text: string, query: string): Piece[] {
  const q = fold(query.trim());
  if (q === "") return [{ text, hit: false }];
  // Folding can change the length of a character, so the search runs on whole characters.
  const chars = [...text];
  const folded = chars.map(fold);
  const out: Piece[] = [];
  let plain = 0;
  let i = 0;
  while (i < chars.length) {
    let end = i;
    let got = "";
    while (end < chars.length && got.length < q.length) got += folded[end++];
    if (got.startsWith(q)) {
      if (i > plain) out.push({ text: chars.slice(plain, i).join(""), hit: false });
      out.push({ text: chars.slice(i, end).join(""), hit: true });
      plain = i = end;
    } else i++;
  }
  if (plain < chars.length) out.push({ text: chars.slice(plain).join(""), hit: false });
  return out;
}
