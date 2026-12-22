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
export const mergeOwner = (m: Minutes, from: SpeakerId, into: SpeakerId): Minutes => ({
  ...m,
  action_items: m.action_items.map((a) => (a.owner === from ? { ...a, owner: into } : a)),
});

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

/** The first half keeps the id. Both get the times that the backend gives them. */
export function splitLine(t: Transcript, id: UtteranceId, at: number, new_id: UtteranceId): Transcript {
  const utterances = t.utterances.flatMap((u): readonly Utterance[] => {
    if (u.id !== id) return [u];
    const chars = [...u.text];
    const cut_ms = u.start_ms + Math.floor(((u.end_ms - u.start_ms) * at) / chars.length);
    const half = (from: number, to?: number) => ({ ...u, text: chars.slice(from, to).join("").trim(), origin: "user" as const });
    return [
      { ...half(0, at), end_ms: cut_ms },
      { ...half(at), id: new_id, start_ms: cut_ms },
    ];
  });
  return { ...t, utterances: utterances.sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms) };
}

/** What a cut does to everything that pointed at the line. */
export function citeBothHalves(m: Minutes, first: UtteranceId, second: UtteranceId): Minutes {
  const cite = <T extends Note>(notes: readonly T[]): readonly T[] => notes.map((n) => ({ ...n, evidence: n.evidence.flatMap((e) => (e === first ? [first, second] : [e])) }));
  return {
    ...m,
    decisions: cite(m.decisions),
    open_questions: cite(m.open_questions),
    action_items: cite(m.action_items),
    chapters: m.chapters.map((c) => ({ ...c, points: cite(c.points) })),
  };
}

export type NoteList = "decisions" | "open_questions";

/** Changes the text of a decision, an open question, a point or an action item, whichever has `id`. */
export function editItem(m: Minutes, id: ItemId, change: { readonly text: string }): Minutes {
  const edit = <T extends Note>(notes: readonly T[]): readonly T[] =>
    notes.some((n) => n.id === id) ? notes.map((n) => (n.id === id ? { ...n, ...change, origin: "user" } : n)) : notes;
  return {
    ...m,
    decisions: edit(m.decisions),
    open_questions: edit(m.open_questions),
    action_items: edit(m.action_items),
    chapters: m.chapters.map((c) => ({ ...c, points: edit(c.points) })),
  };
}

export const editAction = (m: Minutes, id: ItemId, change: Partial<Pick<ActionItem, "owner" | "owner_text" | "due" | "status">>): Minutes => ({
  ...m,
  action_items: m.action_items.map((a) => (a.id === id ? { ...a, ...change, origin: "user" } : a)),
});

export function removeItem(m: Minutes, id: ItemId): Minutes {
  const keep = (n: Note) => n.id !== id;
  return {
    ...m,
    decisions: m.decisions.filter(keep),
    open_questions: m.open_questions.filter(keep),
    action_items: m.action_items.filter(keep),
    chapters: m.chapters.map((c) => ({ ...c, points: c.points.filter(keep) })),
  };
}

export type NewItem = { readonly id: ItemId; readonly text: string; readonly evidence: readonly UtteranceId[] };
export type Place = { readonly list: NoteList | "action_items" } | { readonly chapter: ItemId };

export function addItem(m: Minutes, place: Place, item: NewItem): Minutes {
  const note: Note = { ...item, origin: "user" };
  if ("chapter" in place) return { ...m, chapters: m.chapters.map((c) => (c.id === place.chapter ? { ...c, points: [...c.points, note] } : c)) };
  if (place.list === "action_items") {
    return { ...m, action_items: [...m.action_items, { ...note, owner: null, owner_text: null, due: null, status: "open" }] };
  }
  return { ...m, [place.list]: [...m[place.list], note] };
}

export const editSummary = (m: Minutes, summary: string): Minutes => ({ ...m, summary, summary_origin: "user" });

export const EMPTY_MINUTES: Minutes = {
  summary: "",
  summary_origin: "model",
  chapters: [],
  decisions: [],
  action_items: [],
  open_questions: [],
  terms: [],
};
