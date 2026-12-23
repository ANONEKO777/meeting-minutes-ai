/** One misheard name, put right in every line and in the minutes, and that taken back. */
import type { Minutes, Note, Term, Transcript, Utterance } from "../api/types";

export interface Correction {
  readonly from: string;
  readonly to: string;
}

/** The words of one line, and whose they are. */
export type Worded = Pick<Utterance, "id" | "text" | "origin">;

export interface Words {
  readonly transcript: Transcript;
  readonly minutes: Minutes | null;
}

/** What to write. `minutes` is null when nothing in them changes. */
export interface Rewording {
  readonly lines: readonly Worded[];
  readonly minutes: Minutes | null;
}

export interface Part {
  readonly text: string;
  readonly kind: "same" | "old" | "new";
}

/** A look at one text before and after. `at` is null for the minutes. */
export interface Change {
  readonly at: number | null;
  readonly parts: readonly Part[];
}

const WORD = /[A-Za-z0-9]/;
const escaped = (s: string) => s.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");
/** A word in Latin letters is only met as a whole word, so API is not found in RAPID. */
const whole = (s: string) => `${WORD.test(s[0] ?? "") ? "(?<![A-Za-z0-9])" : ""}${escaped(s)}${WORD.test(s.at(-1) ?? "") ? "(?![A-Za-z0-9])" : ""}`;

/** Cuts a text at every place the correction changes. */
export function marker({ from, to }: Correction): (text: string) => readonly Part[] {
  if (from === "" || to === "" || from === to) return (text) => [{ text, kind: "same" }];
  // 雅婷 to 陳雅婷 must leave the 陳雅婷 that is there, so the right name is met first.
  const contained = to.toLowerCase().includes(from.toLowerCase());
  const found = new RegExp(contained ? `${whole(to)}|${whole(from)}` : whole(from), "giu");
  return (text) => {
    const parts: Part[] = [];
    let done = 0;
    for (const hit of text.matchAll(found)) {
      if (hit[0] === to) continue;
      if (hit.index > done) parts.push({ text: text.slice(done, hit.index), kind: "same" });
      parts.push({ text: hit[0], kind: "old" }, { text: to, kind: "new" });
      done = hit.index + hit[0].length;
    }
    if (done < text.length) parts.push({ text: text.slice(done), kind: "same" });
    return parts;
  };
}

const after = (parts: readonly Part[]) => parts.flatMap((p) => (p.kind === "old" ? [] : [p.text])).join("");

/** `edit` on every text that a person reads in the minutes. */
function mapTexts(m: Minutes, edit: (text: string) => string): Minutes {
  const notes = <T extends Note>(list: readonly T[]): readonly T[] => list.map((n) => ({ ...n, text: edit(n.text) }));
  const some = (text: string | null) => (text === null ? null : edit(text));
  const actions = (list: Minutes["action_items"]) => notes(list).map((a) => ({ ...a, owner_text: some(a.owner_text), due: some(a.due) }));
  return {
    ...m,
    summary: edit(m.summary),
    chapters: m.chapters.map((c) => ({ ...c, title: edit(c.title), points: notes(c.points) })),
    decisions: notes(m.decisions),
    action_items: actions(m.action_items),
    open_questions: notes(m.open_questions),
    proposals: notes(m.proposals),
    // The next run compares what it finds with these.
    removed: { points: notes(m.removed.points), decisions: notes(m.removed.decisions), action_items: actions(m.removed.action_items), open_questions: notes(m.removed.open_questions), proposals: notes(m.removed.proposals) },
  };
}

/** The misheard name and the right one may both be on the list, and then they are one. */
function mergeTerms(terms: readonly Term[], edit: (text: string) => string): readonly Term[] {
  const merged = new Map<string, Term>();
  for (const term of terms) {
    const text = edit(term.text);
    const same = merged.get(text);
    merged.set(text, same ? { ...same, count: same.count + term.count } : { ...term, text });
  }
  return [...merged.values()];
}

export interface Corrected extends Rewording {
  readonly changes: readonly Change[];
}

/** Corrected minutes stay the model's, so the next run may still write them again. A corrected line is the person's, so a run keeps it. */
export function correct({ transcript, minutes }: Words, correction: Correction): Corrected {
  const mark = marker(correction);
  const changes: Change[] = [];
  const edit = (at: number | null) => (text: string) => {
    const parts = mark(text);
    if (!parts.some((p) => p.kind === "old")) return text;
    changes.push({ at, parts });
    return after(parts);
  };
  const lines = transcript.utterances.flatMap((u): readonly Worded[] => {
    const text = edit(u.start_ms)(u.text);
    return text === u.text ? [] : [{ id: u.id, text, origin: "user" }];
  });
  if (!minutes) return { lines, minutes: null, changes };
  const texts = mapTexts(minutes, edit(null));
  const terms = mergeTerms(minutes.terms, (text) => after(mark(text)));
  const same = changes.length === lines.length && terms.every((t, i) => t.text === minutes.terms[i]?.text);
  return { lines, minutes: same ? null : { ...texts, terms }, changes };
}

export const reword = (t: Transcript, lines: readonly Worded[]): Transcript => {
  const byId = new Map(lines.map((l) => [l.id, l]));
  return { ...t, utterances: t.utterances.map((u) => ({ ...u, ...byId.get(u.id) })) };
};

/** Puts back what `done` changed in `before`. A text that a person has changed since then stays as it is `now`. */
export function takeBack(before: Words, done: Rewording, now: Words): Rewording {
  const written = new Map(done.lines.map((l) => [l.id, l.text]));
  const was = new Map(before.transcript.utterances.map((u) => [u.id, u]));
  const lines = now.transcript.utterances.flatMap((u): readonly Worded[] => {
    const old = was.get(u.id);
    return old && written.get(u.id) === u.text ? [{ id: u.id, text: old.text, origin: old.origin }] : [];
  });
  if (!before.minutes || !done.minutes || !now.minutes) return { lines, minutes: null };
  if (now.minutes === done.minutes) return { lines, minutes: before.minutes };
  const texts = (m: Minutes) => {
    const all: string[] = [];
    mapTexts(m, (text) => (all.push(text), text));
    return all;
  };
  const old = texts(before.minutes);
  const back = new Map(texts(done.minutes).flatMap((text, i) => (old[i] === undefined || old[i] === text || old.includes(text) ? [] : [[text, old[i]] as const])));
  const terms = now.minutes.terms === done.minutes.terms ? before.minutes.terms : now.minutes.terms;
  return { lines, minutes: { ...mapTexts(now.minutes, (text) => back.get(text) ?? text), terms } };
}
