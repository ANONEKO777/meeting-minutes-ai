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
