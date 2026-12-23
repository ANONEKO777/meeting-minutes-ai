/** `GET /api/setup`, as `backend/api/setup.py` writes it: the computer, the profile that suits it, and its models. */
import { type JobId, readJobId } from "./types";
import { type Read, flag, list, number, object, oneOf, orNull, text } from "./parse";

export interface Hardware {
  readonly gpu_name: string | null;
  readonly vram_bytes: number | null;
  readonly ram_bytes: number;
  readonly disk_free_bytes: number;
}

export interface Model {
  readonly id: string;
  readonly name: string;
  /** What it does, in Traditional Chinese. */
  readonly purpose: string;
  readonly size_bytes: number;
  readonly license: string;
  readonly license_url: string | null;
  readonly state: "missing" | "installed";
}

export interface Setup {
  readonly hardware: Hardware;
  readonly profile: {
    readonly id: string;
    readonly label: string;
    readonly reason: string;
    readonly warnings: readonly string[];
    /** Whether its speech model is told the person's list of names. */
    readonly uses_terms: boolean;
  };
  readonly models: readonly Model[];
  /** The download that is on, which goes on when the page is loaded again. */
  readonly active_download: JobId | null;
  /** Where meetings and models are kept. */
  readonly folder: string;
}

export const readSetup: Read<Setup> = object<Setup>({
  hardware: object<Hardware>({ gpu_name: orNull(text), vram_bytes: orNull(number), ram_bytes: number, disk_free_bytes: number }),
  profile: object({ id: text, label: text, reason: text, warnings: list(text), uses_terms: flag }),
  models: list(
    object<Model>({
      id: text,
      name: text,
      purpose: text,
      size_bytes: number,
      license: text,
      license_url: orNull(text),
      state: oneOf(["missing", "installed"]),
    }),
  ),
  active_download: orNull(readJobId),
  folder: text,
});

export const missing = (s: Setup): readonly Model[] => s.models.filter((m) => m.state === "missing");
export const totalBytes = (models: readonly Model[]): number => models.reduce((sum, m) => sum + m.size_bytes, 0);
