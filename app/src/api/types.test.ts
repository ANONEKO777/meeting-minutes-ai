import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { readDetail } from "./types";

const sample = (): Record<string, unknown> => JSON.parse(readFileSync(new URL("../../../contract/detail.sample.json", import.meta.url), "utf8"));

describe("readDetail", () => {
  it("keeps every value of the contract sample", () => {
    const { schema_version, ...rest } = sample();
    expect(schema_version).toBe(1);
    expect(readDetail(sample(), "detail")).toEqual(rest);
  });

  it("accepts a meeting that has not been processed", () => {
    const detail = readDetail({ ...sample(), transcript: null, minutes: null, active_job: "j1" }, "detail");
    expect(detail).toMatchObject({ transcript: null, minutes: null, active_job: "j1" });
  });

  it("names the field that is wrong", () => {
    const bad = sample();
    (bad["minutes"] as { decisions: { evidence: unknown }[] }).decisions[0]!.evidence = "u1";
    expect(() => readDetail(bad, "detail")).toThrow("detail.minutes.decisions[0].evidence");
  });
});
