/**
 * The shapes of `backend/core/model.py`, with the field names they have on the wire, and the readers
 * that turn a reply into them. Times are whole milliseconds from the start of the meeting's audio.
 */
import { type Read, ShapeError, flag, list, number, object, oneOf, orNull, text } from "./parse";

declare const brand: unique symbol;
type Id<Name extends string> = string & { readonly [brand]: Name };

export type MeetingId = Id<"Meeting">;
export type SpeakerId = Id<"Speaker">;
export type UtteranceId = Id<"Utterance">;
export type ItemId = Id<"Item">;
export type JobId = Id<"Job">;

const isId = <T extends Id<string>>(v: unknown): v is T => typeof v === "string" && v !== "";
const id =
  <T extends Id<string>>(): Read<T> =>
  (v, at) => {
    if (isId<T>(v)) return v;
    throw new ShapeError(`${at}: expected an id`);
  };

export const readMeetingId = id<MeetingId>();
export const readSpeakerId = id<SpeakerId>();
export const readUtteranceId = id<UtteranceId>();
export const readItemId = id<ItemId>();
export const readJobId = id<JobId>();

export const TRACKS = ["mix", "mic", "system"] as const;
export type Track = (typeof TRACKS)[number];
export const ORIGINS = ["model", "user"] as const;
export type Origin = (typeof ORIGINS)[number];
export const MEETING_STATES = ["recording", "ready", "processing", "done", "failed"] as const;
export type MeetingState = (typeof MEETING_STATES)[number];
export const STEPS = ["audio", "vad", "asr", "diarize", "merge", "minutes"] as const;
export type Step = (typeof STEPS)[number];
export const ACTION_STATUSES = ["open", "done", "cancelled"] as const;
export type ActionStatus = (typeof ACTION_STATUSES)[number];
export const EXPORT_FORMATS = ["md", "docx", "srt", "vtt", "mindmap.md"] as const;
export type ExportFormat = (typeof EXPORT_FORMATS)[number];

/** How the last run that was not cancelled ended. */
export interface LastRun {
  /** The steps that were left out because something they need is not installed. */
  readonly skipped: readonly Step[];
  readonly problem: string | null;
}

export interface Meeting {
  readonly id: MeetingId;
  readonly title: string;
  readonly created_at: string;
  readonly duration_ms: number;
  readonly source: "imported" | "recorded";
  readonly state: MeetingState;
  readonly speaker_count: number | null;
  readonly series_id: string | null;
  readonly last_run: LastRun | null;
}

export interface Speaker {
  readonly id: SpeakerId;
  readonly label: string;
  readonly name: string | null;
}

export interface Utterance {
  readonly id: UtteranceId;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly speaker_id: SpeakerId | null;
  readonly text: string;
  readonly track: Track;
  readonly origin: Origin;
}

export interface Transcript {
  readonly speakers: readonly Speaker[];
  readonly utterances: readonly Utterance[];
}

export interface Note {
  readonly id: ItemId;
  readonly text: string;
  readonly evidence: readonly UtteranceId[];
  readonly origin: Origin;
}

export interface ActionItem extends Note {
  readonly owner: SpeakerId | null;
  readonly owner_text: string | null;
  readonly due: string | null;
  readonly status: ActionStatus;
}

export interface Chapter {
  readonly id: ItemId;
  readonly title: string;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly points: readonly Note[];
}

export interface Term {
  readonly text: string;
  readonly kind: string;
  readonly count: number;
  readonly first: UtteranceId;
}

/** What a person deleted, as it stood, so that the next run leaves it out. */
export interface Removed {
  readonly points: readonly Note[];
  readonly decisions: readonly Note[];
  readonly action_items: readonly ActionItem[];
  readonly open_questions: readonly Note[];
  readonly proposals: readonly Note[];
}

export interface Span {
  readonly start_ms: number;
  readonly end_ms: number;
}

export interface Minutes {
  readonly summary: string;
  readonly summary_origin: Origin;
  readonly chapters: readonly Chapter[];
  readonly decisions: readonly Note[];
  readonly action_items: readonly ActionItem[];
  readonly open_questions: readonly Note[];
  readonly terms: readonly Term[];
  readonly removed: Removed;
  /** The stretches the model could not read, at least in part, so something may be missing. */
  readonly gaps: readonly Span[];
  /** What somebody suggested and the model did not see settled. Many of these were agreed on after all. */
  readonly proposals: readonly Note[];
}

export interface MeetingDetail {
  readonly meeting: Meeting;
  /** Null until the recording has been turned into text. */
  readonly transcript: Transcript | null;
  readonly minutes: Minutes | null;
  readonly active_job: JobId | null;
}

export interface LiveCaption {
  readonly id: string;
  readonly track: Track;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly text: string;
  readonly final: boolean;
}

export const readMeeting = object<Meeting>({
  id: readMeetingId,
  title: text,
  created_at: text,
  duration_ms: number,
  source: oneOf(["imported", "recorded"]),
  state: oneOf(MEETING_STATES),
  speaker_count: orNull(number),
  series_id: orNull(text),
  last_run: orNull(object<LastRun>({ skipped: list(oneOf(STEPS)), problem: orNull(text) })),
});

const readTranscript = object<Transcript>({
  speakers: list(object<Speaker>({ id: readSpeakerId, label: text, name: orNull(text) })),
  utterances: list(
    object<Utterance>({
      id: readUtteranceId,
      start_ms: number,
      end_ms: number,
      speaker_id: orNull(readSpeakerId),
      text,
      track: oneOf(TRACKS),
      origin: oneOf(ORIGINS),
    }),
  ),
});

const note = { id: readItemId, text, evidence: list(readUtteranceId), origin: oneOf(ORIGINS) };
const readNotes = list(object<Note>(note));
const readActionItems = list(
  object<ActionItem>({
    ...note,
    owner: orNull(readSpeakerId),
    owner_text: orNull(text),
    due: orNull(text),
    status: oneOf(ACTION_STATUSES),
  }),
);

export const readMinutes = object<Minutes>({
  summary: text,
  summary_origin: oneOf(ORIGINS),
  chapters: list(object<Chapter>({ id: readItemId, title: text, start_ms: number, end_ms: number, points: readNotes })),
  decisions: readNotes,
  action_items: readActionItems,
  open_questions: readNotes,
  terms: list(object<Term>({ text, kind: text, count: number, first: readUtteranceId })),
  removed: object<Removed>({ points: readNotes, decisions: readNotes, action_items: readActionItems, open_questions: readNotes, proposals: readNotes }),
  gaps: list(object<Span>({ start_ms: number, end_ms: number })),
  proposals: readNotes,
});

export const readDetail = object<MeetingDetail>({
  meeting: readMeeting,
  transcript: orNull(readTranscript),
  minutes: orNull(readMinutes),
  active_job: orNull(readJobId),
});

export const readCaption = object<LiveCaption>({
  id: text,
  track: oneOf(TRACKS),
  start_ms: number,
  end_ms: number,
  text,
  final: flag,
});
