import { expect, test } from "vitest";
import { answer } from "./main";

test("the stand-in answers", () => expect(answer).toBe(42));
