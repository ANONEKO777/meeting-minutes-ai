/** Every change a person can make, as a function from the old value to the new one. */
import type { ActionItem, ItemId, Minutes, Note, SpeakerId, Transcript, Utterance, UtteranceId } from "../api/types";

/** An empty name takes the name away, so the label shows again. */
export const renameSpeaker = (t: Transcript, id: SpeakerId, name: string): Transcript => ({
  ...t,
  speakers: t.speakers.map((s) => (s.id === id ? { ...s, name: name.trim() || null } : s)),
});

export const mergeSpeakers = (t: Transcript, from: SpeakerId, into: SpeakerId): Transcript =>
  from === into
    ? t
    : {
        speakers: t.speakers.filter((s) => s.id !== from),
        utterances: t.utterances.map((u) => (u.speaker_id === from ? { ...u, speaker_id: into } : u)),
      };

/** What a merge does to the action items of the speaker that goes away. */
export function mergeOwner(m: Minutes, from: SpeakerId, into: SpeakerId): Minutes {
  const move = (items: readonly ActionItem[]) => items.map((a) => (a.owner === from ? { ...a, owner: into } : a));
  return { ...m, action_items: move(m.action_items), removed: { ...m.removed, action_items: move(m.removed.action_items) } };
}

export const editLine = (t: Transcript, id: UtteranceId, change: Partial<Pick<Utterance, "text" | "speaker_id">>): Transcript => ({
  ...t,
  utterances: t.utterances.map((u) => (u.id === id ? { ...u, ...change, origin: "user" } : u)),
});

export interface Cut {
  readonly text: string;
  /** How many characters of `text` go to the first half, counted the way the backend does, not in UTF-16 units. */
  readonly at: number;
}

const WORDS = /[\p{L}\p{N}]/u;

/** The cut of what stands in the editor at `caret`, or null where one side would have no words. */
export function cutAt(written: string, caret: number): Cut | null {
  if (!WORDS.test(written.slice(0, caret)) || !WORDS.test(written.slice(caret))) return null;
  return { text: written.trim(), at: [...written.slice(0, caret).trimStart()].length };
}

const inOrder = (lines: readonly Utterance[]) => [...lines].sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms);

/** When `before` ends and `after` begins, by their lengths. The backend counts the same way. */
function cutMs(start_ms: number, end_ms: number, before: string, after: string): number {
  const [first, second] = [[...before].length, [...after].length];
  return start_ms + Math.floor(((end_ms - start_ms) * first) / (first + second));
}

/** The first half keeps the id and the space at the cut. Both get the times that the backend gives them. */
export function splitLine(t: Transcript, id: UtteranceId, at: number, new_id: UtteranceId): Transcript {
  const utterances = t.utterances.flatMap((u): readonly Utterance[] => {
    if (u.id !== id) return [u];
    const after = [...u.text].slice(at).join("").trimStart();
    const before = u.text.slice(0, u.text.length - after.length);
    const cut_ms = cutMs(u.start_ms, u.end_ms, before, after);
    return [
      { ...u, text: before, end_ms: cut_ms, origin: "user" },
      { ...u, id: new_id, text: after, start_ms: cut_ms, origin: "user" },
    ];
  });
  return { ...t, utterances: inOrder(utterances) };
}

/** How far a cut may be from the share of its halves once other cuts of the line are joined. */
const CUT_ROUNDING_MS = 2;
const ASCII = /^[\x00-\x7f]$/;

/** The words of two lines in one. Two halves of a cut give back what was cut, even inside a word. */
function wholeText(a: Utterance, b: Utterance): string {
  const halves = a.origin === "user" && b.origin === "user" && a.end_ms === b.start_ms && Math.abs(a.end_ms - cutMs(a.start_ms, b.end_ms, a.text, b.text)) <= CUT_ROUNDING_MS;
  const spaced = !halves && ASCII.test(a.text.slice(-1)) && ASCII.test(b.text.slice(0, 1)) && !/\s$/.test(a.text);
  return spaced ? `${a.text} ${b.text}` : a.text + b.text;
}

/** The line keeps its id and its speaker, and `next` goes away. */
export function joinLines(t: Transcript, id: UtteranceId, next: UtteranceId): Transcript {
  const [a, b] = [id, next].map((one) => t.utterances.find((u) => u.id === one));
  if (!a || !b) return t;
  const whole: Utterance = { ...a, text: wholeText(a, b), end_ms: Math.max(a.end_ms, b.end_ms), origin: "user" };
  return { ...t, utterances: inOrder(t.utterances.flatMap((u) => (u === b ? [] : [u === a ? whole : u]))) };
}

const withEvidence = (m: Minutes, change: (evidence: readonly UtteranceId[]) => readonly UtteranceId[]): Minutes => {
  const cite = <T extends Note>(notes: readonly T[]): readonly T[] => notes.map((n) => ({ ...n, evidence: change(n.evidence) }));
  return {
    ...m,
    decisions: cite(m.decisions),
    open_questions: cite(m.open_questions),
    proposals: cite(m.proposals),
    action_items: cite(m.action_items),
    chapters: m.chapters.map((c) => ({ ...c, points: cite(c.points) })),
    removed: {
      points: cite(m.removed.points),
      decisions: cite(m.removed.decisions),
      action_items: cite(m.removed.action_items),
      open_questions: cite(m.removed.open_questions),
      proposals: cite(m.removed.proposals),
    },
  };
};

/** What a cut does to everything that pointed at the line. */
export const citeBothHalves = (m: Minutes, first: UtteranceId, second: UtteranceId): Minutes => withEvidence(m, (evidence) => evidence.flatMap((e) => (e === first ? [first, second] : [e])));

/** What joining does to everything that pointed at the line that goes away. */
export function citeKeptLine(m: Minutes, gone: UtteranceId, kept: UtteranceId): Minutes {
  const line = (e: UtteranceId) => (e === gone ? kept : e);
  return { ...withEvidence(m, (evidence) => [...new Set(evidence.map(line))]), terms: m.terms.map((term) => ({ ...term, first: line(term.first) })) };
}

export type NoteList = "decisions" | "open_questions";

/** Changes the text of the item that has `id`, in whichever list it is. */
export function editItem(m: Minutes, id: ItemId, change: { readonly text: string }): Minutes {
  const edit = <T extends Note>(notes: readonly T[]): readonly T[] =>
    notes.some((n) => n.id === id) ? notes.map((n) => (n.id === id ? { ...n, ...change, origin: "user" } : n)) : notes;
  return {
    ...m,
    decisions: edit(m.decisions),
    open_questions: edit(m.open_questions),
    proposals: edit(m.proposals),
    action_items: edit(m.action_items),
    chapters: m.chapters.map((c) => ({ ...c, points: edit(c.points) })),
  };
}

export const editAction = (m: Minutes, id: ItemId, change: Partial<Pick<ActionItem, "owner" | "owner_text" | "due" | "status">>): Minutes => ({
  ...m,
  action_items: m.action_items.map((a) => (a.id === id ? { ...a, ...change, origin: "user" } : a)),
});

/** Moves an item to what was deleted, where the next run finds it and leaves it out. */
export function removeItem(m: Minutes, id: ItemId): Minutes {
  const keep = (n: Note) => n.id !== id;
  const gone = (n: Note) => n.id === id;
  return {
    ...m,
    decisions: m.decisions.filter(keep),
    open_questions: m.open_questions.filter(keep),
    proposals: m.proposals.filter(keep),
    action_items: m.action_items.filter(keep),
    chapters: m.chapters.map((c) => ({ ...c, points: c.points.filter(keep) })),
    removed: {
      points: [...m.removed.points, ...m.chapters.flatMap((c) => c.points.filter(gone))],
      decisions: [...m.removed.decisions, ...m.decisions.filter(gone)],
      action_items: [...m.removed.action_items, ...m.action_items.filter(gone)],
      open_questions: [...m.removed.open_questions, ...m.open_questions.filter(gone)],
      proposals: [...m.removed.proposals, ...m.proposals.filter(gone)],
    },
  };
}

/** Tells when a note was said, and puts one into a list before the first that was said later. */
function byTime(t: Transcript) {
  const starts = new Map(t.utterances.map((u) => [u.id, u.start_ms]));
  const said = (n: Note) => Math.min(...n.evidence.map((e) => starts.get(e) ?? Infinity));
  const insert = <T extends Note>(notes: readonly T[], item: T | undefined): readonly T[] => {
    if (!item) return notes;
    const later = notes.findIndex((n) => said(n) > said(item));
    return notes.toSpliced(later < 0 ? notes.length : later, 0, item);
  };
  return { said, insert };
}

/** Puts a deleted item back. A point needs a chapter to go to. */
export function restoreItem(m: Minutes, id: ItemId, t: Transcript): Minutes {
  const { said, insert } = byTime(t);
  const keep = (n: Note) => n.id !== id;
  const back = <T extends Note>(notes: readonly T[], removed: readonly T[]) => insert(notes, removed.find((n) => n.id === id));
  const { removed } = m;
  const point = removed.points.find((n) => n.id === id);
  if (point && m.chapters.length === 0) return m;
  const chapter = point && Math.max(0, m.chapters.findLastIndex((c) => c.start_ms <= said(point)));
  return {
    ...m,
    decisions: back(m.decisions, removed.decisions),
    open_questions: back(m.open_questions, removed.open_questions),
    proposals: back(m.proposals, removed.proposals),
    action_items: back(m.action_items, removed.action_items),
    chapters: m.chapters.map((c, i) => (i === chapter ? { ...c, points: back(c.points, removed.points) } : c)),
    removed: {
      points: removed.points.filter(keep),
      decisions: removed.decisions.filter(keep),
      action_items: removed.action_items.filter(keep),
      open_questions: removed.open_questions.filter(keep),
      proposals: removed.proposals.filter(keep),
    },
  };
}

export type Settled = "decisions" | "action_items";

const asTask = (note: Note): ActionItem => ({ ...note, owner: null, owner_text: null, due: null, status: "open" });

/** Makes a proposal, a decision or an action item one of the `to` list. It is the person's then, and keeps its id and where it was said. */
export function turnItem(m: Minutes, id: ItemId, to: Settled, t: Transcript): Minutes {
  const keep = (n: Note) => n.id !== id;
  const item = [...m.proposals, ...m.decisions, ...m.action_items].find((n) => n.id === id);
  if (!item || m[to].some((n) => n.id === id)) return m;
  const { insert } = byTime(t);
  const note: Note = { id, text: item.text, evidence: item.evidence, origin: "user" };
  return {
    ...m,
    proposals: m.proposals.filter(keep),
    decisions: insert(m.decisions.filter(keep), to === "decisions" ? note : undefined),
    action_items: insert(m.action_items.filter(keep), to === "action_items" ? asTask(note) : undefined),
  };
}

/** Takes that back: the item is where it was in `before` and as it was. Whatever else was changed since then stays. */
export function turnBack(m: Minutes, id: ItemId, before: Minutes, t: Transcript): Minutes {
  const { insert } = byTime(t);
  const was = <T extends Note>(now: readonly T[], then: readonly T[]) => insert(now.filter((n) => n.id !== id), then.find((n) => n.id === id));
  return { ...m, proposals: was(m.proposals, before.proposals), decisions: was(m.decisions, before.decisions), action_items: was(m.action_items, before.action_items) };
}

export type NewItem = { readonly id: ItemId; readonly text: string; readonly evidence: readonly UtteranceId[] };
export type Place = { readonly list: NoteList | "action_items" } | { readonly chapter: ItemId };

export function addItem(m: Minutes, place: Place, item: NewItem): Minutes {
  const note: Note = { ...item, origin: "user" };
  if ("chapter" in place) return { ...m, chapters: m.chapters.map((c) => (c.id === place.chapter ? { ...c, points: [...c.points, note] } : c)) };
  if (place.list === "action_items") {
    return { ...m, action_items: [...m.action_items, asTask(note)] };
  }
  return { ...m, [place.list]: [...m[place.list], note] };
}

export const editSummary = (m: Minutes, summary: string): Minutes => ({ ...m, summary, summary_origin: "user" });
