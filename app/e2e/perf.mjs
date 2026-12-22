// Times the work on a three hour transcript of 4000 lines.   node e2e/perf.mjs [edge|webkit]
// A frame time says how long the page kept the next picture waiting. 17 ms is a screen that never waits.
import { BROWSERS, openPage, servePage, startMock } from "./lib.mjs";

const which = process.argv[2] ?? "edge";
const page = await servePage();
const mock = await startMock();
const browser = await BROWSERS[which]();
const s = await openPage(browser, page, mock);
const { p } = s;

/** Runs `act` in the page and gives the time until the picture after it. */
const paint = (act, arg) =>
  p.evaluate(
    async ([source, arg]) => {
      const start = performance.now();
      await new Function("arg", `return (${source})(arg)`)(arg);
      await new Promise((r) => requestAnimationFrame(() => setTimeout(r)));
      return performance.now() - start;
    },
    [act.toString(), arg],
  );
const watchFrames = () =>
  p.evaluate(() => {
    window.frames_ = [];
    let last = performance.now();
    const tick = (now) => {
      window.frames_.push(now - last);
      last = now;
      window.watching_ = requestAnimationFrame(tick);
    };
    window.watching_ = requestAnimationFrame(tick);
  });
const frames = () =>
  p.evaluate(() => {
    cancelAnimationFrame(window.watching_);
    const f = window.frames_.slice(2).sort((a, b) => a - b);
    const at = (q) => Math.round(f[Math.floor((f.length - 1) * q)]);
    return { frames: f.length, median: at(0.5), p95: at(0.95), worst: at(1), over50: f.filter((x) => x > 50).length };
  });
const row = (name, value) => console.log(name.padEnd(46), typeof value === "number" ? `${Math.round(value)} ms` : JSON.stringify(value));
const spread = async (name, times, act) => {
  const all = [];
  for (let i = 0; i < times; i++) all.push(await act(i));
  all.sort((a, b) => a - b);
  row(name, { median_ms: Math.round(all[Math.floor(times / 2)]), worst_ms: Math.round(all.at(-1)), runs: times });
};

await s.id("meetings").waitFor();
await watchFrames();
await p.waitForTimeout(1500);
row(`${which}: frames of the short meetings list`, await frames());
const t0 = Date.now();
await p.getByRole("link", { name: /三小時/ }).click();
await p.locator("#line-3999").waitFor({ state: "attached" });
row(`${which}: open, click to 4000 lines`, Date.now() - t0);
row("elements in the page", { count: await p.evaluate(() => document.querySelectorAll("*").length) });

const list = s.id("lines");
await list.hover();
await watchFrames();
for (let i = 0; i < 120; i++) await p.mouse.wheel(0, 700);
await p.waitForTimeout(300);
const moved = await list.evaluate((el) => Math.round(el.scrollTop));
row("wheel, 120 steps of 700 px", { ...(await frames()), moved });

await watchFrames();
await list.evaluate(async (el) => {
  for (let i = 1; i <= 60; i++) {
    el.scrollTop = ((i * 37) % 60) * (el.scrollHeight / 60);
    await new Promise((r) => requestAnimationFrame(r));
  }
});
row("60 jumps over the whole list", await frames());

const lineText = (i) => p.locator(`[data-line='${i}'] .said`);
const enter = [];
const keys = [];
for (const i of [5, 1200, 2500, 3990]) {
  await p.evaluate((i) => document.getElementById(`line-${i}`).scrollIntoView({ block: "center" }), i);
  await lineText(i).dblclick();
  const box = p.getByLabel("這一句的文字");
  await box.waitFor();
  for (const c of ["改", "過", "的"]) {
    keys.push(await paint((c) => document.execCommand("insertText", false, c), c));
  }
  enter.push(await paint(() => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }))));
  if (!(await lineText(i).textContent()).endsWith("改過的")) throw new Error(`line ${i} was not changed`);
}
const summary = (a) => ({ median_ms: Math.round(a.sort((x, y) => x - y)[a.length >> 1]), worst_ms: Math.round(a.at(-1)), runs: a.length });
row("a character while editing", summary(keys));
row("Enter to saved text on the screen", summary(enter));

await spread("rename a speaker of about 1500 lines", 4, async (i) => {
  await s.id("speaker-s1").getByRole("button", { name: /說話者名稱/ }).click();
  await p.keyboard.type(`名字${i}`);
  return paint(() => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })));
});
await spread("one more letter in the search", 6, async (i) => {
  await s.id("search").focus();
  return paint((c) => document.execCommand("insertText", false, c), "這個 API"[i]);
});
await s.id("search").fill("");
await spread("back to the transcript tab", 4, async () => {
  await p.getByRole("tab", { name: "會議紀錄" }).click();
  return paint(() => document.getElementById("tab-transcript").click());
});
await p.locator("#line-10 .said").click();
await watchFrames();
await p.waitForTimeout(6000);
row("playing for 6 s, the mark follows", await frames());

await browser.close();
await page.close();
mock.close();
process.exit(0);
