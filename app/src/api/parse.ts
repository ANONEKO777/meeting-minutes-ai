/** Small readers for data that comes from outside. Each one throws a `ShapeError` that names the field. */

export class ShapeError extends Error {}

export type Read<T> = (value: unknown, at: string) => T;
export type Fields = Record<string, unknown>;

const wrong = (at: string, wanted: string): never => {
  throw new ShapeError(`${at}: expected ${wanted}`);
};

export const text: Read<string> = (v, at) => (typeof v === "string" ? v : wrong(at, "text"));
export const number: Read<number> = (v, at) => (typeof v === "number" && Number.isFinite(v) ? v : wrong(at, "a number"));
export const flag: Read<boolean> = (v, at) => (typeof v === "boolean" ? v : wrong(at, "true or false"));

export const orNull =
  <T>(read: Read<T>): Read<T | null> =>
  (v, at) =>
    v === null || v === undefined ? null : read(v, at);

export const oneOf =
  <const T extends string>(options: readonly T[]): Read<T> =>
  (v, at) =>
    options.find((o) => o === v) ?? wrong(at, options.join(" | "));

export const list =
  <T>(read: Read<T>): Read<readonly T[]> =>
  (v, at) =>
    Array.isArray(v) ? v.map((item: unknown, i) => read(item, `${at}[${i}]`)) : wrong(at, "a list");

const isFields = (v: unknown): v is Fields => typeof v === "object" && v !== null && !Array.isArray(v);

export const fields: Read<Fields> = (v, at) => (isFields(v) ? v : wrong(at, "an object"));

/** Reads an object field by field. The result has exactly the keys of `shape`. */
export const object =
  <T extends object>(shape: { readonly [K in keyof T]: Read<T[K]> }): Read<T> =>
  (v, at) => {
    const o = fields(v, at);
    const out: Partial<T> = {};
    for (const key in shape) out[key] = shape[key](o[key], `${at}.${key}`);
    return out as T;
  };
