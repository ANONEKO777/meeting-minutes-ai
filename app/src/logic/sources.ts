import type { Access, CaptureSources, Named, SystemSource } from "../api/shell";

const MEETING_APPS = /teams|discord|zoom|webex|skype|slack|\bqq\b|wechat|weixin|voov|tencent|line\b|meet|gather/i;

export interface Choice extends Named {
  readonly kind: SystemSource["kind"];
}

export interface Remembered {
  readonly microphone: string | null;
  /** By name, because the id of a program changes each time it starts. */
  readonly system: { readonly kind: SystemSource["kind"]; readonly name: string } | null;
}

export interface CapturePlan {
  readonly microphones: readonly Named[];
  readonly choices: readonly Choice[];
  readonly microphone: string | null;
  readonly system: Choice | null;
}

const usable = (access: Access) => access === "granted" || access === "permission_needed";

/** What can be recorded on this computer, and the choice to start with, so that most people only press start. */
export function planCapture(s: CaptureSources, remembered: Remembered | null): CapturePlan {
  const microphones = usable(s.microphone_access) ? s.microphones : [];
  const apps = usable(s.app_access) ? s.apps.toSorted((a, b) => Number(b.playing) - Number(a.playing)).map((a): Choice => ({ id: a.id, name: a.name, kind: "app" })) : [];
  const outputs = usable(s.output_access) ? s.outputs.map((o): Choice => ({ ...o, kind: "output" })) : [];
  const isMeeting = (c: Choice) => MEETING_APPS.test(c.name);
  const choices = [...apps.filter(isMeeting), ...apps.filter((c) => !isMeeting(c)), ...outputs];
  const wantedMic = remembered?.microphone;
  const wanted = remembered?.system;
  return {
    microphones,
    choices,
    microphone: wantedMic === null ? null : (microphones.find((m) => m.id === wantedMic) ?? microphones[0])?.id ?? null,
    system:
      wanted === null ? null : (choices.find((c) => c.kind === wanted?.kind && c.name === wanted.name) ?? apps.find(isMeeting) ?? outputs[0] ?? null),
  };
}

export const canRecord = (s: CaptureSources): boolean => [s.microphone_access, s.output_access, s.app_access].some((a) => a !== "unsupported");
