// Pictures of every screen, light and dark, in the two window sizes.
//   node e2e/shots.mjs <folder> [edge|webkit] [name filter]
import { join } from "node:path";
import { BROWSERS, folder, openPage, servePage, startMock } from "./lib.mjs";

const [out, which = "edge", only = ""] = process.argv.slice(2);
if (!out) throw new Error("usage: shots.mjs <folder> [edge|webkit] [name filter]");
folder(out);

const menu = (s, name) => s.p.getByRole("menuitem", { name });
const play = async (s) => {
  await s.p.locator("[data-line='7'] .time").click();
  await s.p.waitForTimeout(500);
};
const withProposals = async (s, mock, proposals) => {
  await mock.control({ stepMs: 100, proposals });
  await SCREENS["16-minutes"](s);
  await s.id("more").click();
  await menu(s, "重新整理會議紀錄").click();
  await s.p.locator(".rerun").waitFor();
  await s.p.locator(".rerun").waitFor({ state: "detached" });
};
const SCREENS = {
  "01-meetings": async (s, mock) => {
    await mock.control({ stepMs: 4000 });
    await s.open("");
    await s.p.locator("[data-testid=meeting-m-ready] button", { hasText: "開始整理" }).click();
    await s.p.waitForTimeout(6000);
  },
  "02-meetings-empty": async (s, mock) => {
    await mock.control({ empty: true });
    await s.open("");
  },
  "03-import": async (s) => {
    await s.open("");
    await s.id("import").click();
  },
  "04-record-prepare": (s) => s.open("record"),
  "05-record-ask": async (s, mock) => {
    await mock.control({ microphone: "permission_needed", output: "permission_needed", app: "unsupported" });
    await s.open("record");
  },
  "06-record-refused": async (s, mock) => {
    await mock.control({ microphone: "permission_refused", output: "permission_refused", app: "unsupported" });
    await s.open("record");
  },
  "07-record-unsupported": async (s, mock) => {
    await mock.control({ microphone: "unsupported", output: "unsupported", app: "unsupported" });
    await s.open("record");
  },
  "08-recording": async (s, mock) => {
    await mock.control({ captionMs: 120 });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.waitForTimeout(5200);
  },
  "09-recording-no-captions": async (s, mock) => {
    await mock.control({ liveFails: true });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.waitForTimeout(800);
  },
  "10-processing": async (s, mock) => {
    await mock.control({ captionMs: 60 });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.waitForTimeout(2500);
    await s.id("stop-recording").click();
    await s.p.waitForTimeout(3600);
  },
  "11-failed": (s) => s.open("meeting/m-failed"),
  "12-transcript": async (s) => {
    await s.open("meeting/m-week");
    await play(s);
    await s.p.hover("[data-line='4'] .said");
  },
  "13-transcript-search": async (s) => {
    await s.open("meeting/m-week");
    await s.id("search").fill("api");
  },
  "14-transcript-edit": async (s) => {
    await s.open("meeting/m-week");
    await s.p.locator("[data-line='8'] .said").dblclick();
  },
  "28-transcript-cut": async (s) => {
    await s.open("meeting/m-week");
    await s.p.locator("[data-line='8'] .said").dblclick();
    await s.p.keyboard.press("Home");
    for (let i = 0; i < 6; i++) await s.p.keyboard.press("ArrowRight");
  },
  "29-transcript-cut-done": async (s) => {
    await SCREENS["28-transcript-cut"](s);
    await s.p.getByRole("button", { name: /從這裡切成兩句/ }).click();
    await s.p.keyboard.press("s");
  },
  "30-transcript-join-menu": async (s) => {
    await s.open("meeting/m-week");
    await s.p.locator("[data-line='8']").hover();
    await s.p.locator("[data-line='8'] .line-more").click();
  },
  "31-transcript-join-ask": async (s, mock) => {
    await s.open("meeting/m-week");
    const lines = (await mock.record("m-week")).transcript.utterances;
    const i = lines.findIndex((u, k) => k > 5 && u.speaker_id !== lines[k + 1].speaker_id);
    await s.p.locator(`[data-line='${i}']`).hover();
    await s.p.locator(`[data-line='${i}'] .line-more`).click();
    await menu(s, /^和下一句合併/).click();
  },
  "15-speaker-menu": async (s) => {
    await s.open("meeting/m-week");
    await s.p.locator(".line.first .who").nth(1).click();
  },
  "16-minutes": async (s) => {
    await s.open("meeting/m-week");
    await s.p.getByRole("tab", { name: "會議紀錄" }).click();
  },
  "32-minutes-gaps": async (s, mock) => {
    await mock.control({ stepMs: 100, gaps: [[600_000, 900_000], [1_500_000, 1_740_000]] });
    await SCREENS["16-minutes"](s);
    await s.id("more").click();
    await menu(s, "重新整理會議紀錄").click();
    await s.p.locator("#m-gaps").waitFor();
  },
  "33-minutes-deleted": async (s) => {
    await SCREENS["16-minutes"](s);
    for (const id of ["d1", "a2", "p0a"]) {
      await s.id(`item-${id}`).hover();
      await s.id(`item-${id}`).getByRole("button", { name: "刪除" }).click();
    }
    await s.p.getByText("刪除過的 3 項").click();
    await s.p.locator(".deleted").evaluate((el) => el.scrollIntoView({ block: "end" }));
  },
  "42-minutes-proposals-3": async (s) => {
    await SCREENS["16-minutes"](s);
    await s.p.locator("#m-questions").evaluate((el) => el.scrollIntoView());
  },
  "43-minutes-proposals-15": async (s, mock) => {
    await withProposals(s, mock, 15);
    await s.p.locator("#m-questions").evaluate((el) => el.scrollIntoView());
  },
  "44-minutes-proposals-all": async (s, mock) => {
    await withProposals(s, mock, 15);
    await s.button("看其他 11 項").click();
    await s.p.locator("#m-proposals").evaluate((el) => el.scrollIntoView());
  },
  "45-minutes-proposals-0": async (s, mock) => {
    await withProposals(s, mock, 0);
    await s.p.locator("#m-questions").evaluate((el) => el.scrollIntoView());
  },
  "46-minutes-turned": async (s) => {
    await SCREENS["16-minutes"](s);
    await s.id("item-r2").getByRole("button", { name: /^改成待辦/ }).click();
    await s.id("item-a1").hover();
  },
  "34-mindmap-gap": async (s, mock) => {
    await SCREENS["32-minutes-gaps"](s, mock);
    await s.p.getByRole("tab", { name: "心智圖" }).click();
  },
  "17-mindmap": async (s) => {
    await s.open("meeting/m-week");
    await s.p.getByRole("tab", { name: "心智圖" }).click();
  },
  "18-stats": async (s) => {
    await s.open("meeting/m-week");
    await s.p.getByRole("tab", { name: "發言統計" }).click();
  },
  "19-export-menu": async (s) => {
    await s.open("meeting/m-week");
    await s.id("export").click();
    await menu(s, "字幕（SRT）").waitFor();
  },
  "20-first-start": async (s, mock) => {
    await mock.control({ setup: "missing" });
    await s.open("setup");
  },
  "21-downloading": async (s, mock) => {
    await mock.control({ setup: "missing", stepMs: 6000 });
    await s.open("setup");
    await s.id("download").click();
    await s.p.waitForTimeout(3000);
  },
  "35-names": async (s) => {
    await s.open("settings");
    await s.id("names").fill("陳柏翰、林郁婷、星橋專案、聯發科、Kubernetes、PostgreSQL");
    await s.id("save-names").click();
    await s.p.getByText("已儲存").waitFor();
  },
  "36-names-whisper": async (s, mock) => {
    await mock.control({ usesTerms: false });
    await s.open("settings");
    await s.id("names").fill("陳柏翰\n林");
    await s.id("save-names").click();
    await s.p.getByRole("alert").waitFor();
  },
  "37-term-menu": async (s) => {
    await SCREENS["16-minutes"](s);
    await s.p.getByRole("button", { name: "「冠羽」的動作" }).click();
  },
  "38-correct": async (s) => {
    await SCREENS["37-term-menu"](s);
    await menu(s, "更正聽錯的字…").click();
    await s.id("right-name").fill("冠宇");
  },
  "39-corrected": async (s) => {
    await SCREENS["38-correct"](s);
    await s.id("correct-all").click();
    await s.button("復原").waitFor();
  },
  "40-search-correct": async (s) => {
    await s.open("meeting/m-week");
    await s.id("search").fill("冠羽");
    await s.button("全部更正…").waitFor();
  },
  "41-listen-again": async (s) => {
    await s.open("meeting/m-week");
    await s.id("more").click();
    await menu(s, "用詞彙表重新辨識…").click();
  },
  "22-settings": async (s) => {
    await s.open("settings");
    await s.id("update-check").click();
    await s.id("update-install").waitFor();
  },
  "24-recording-failed": async (s, mock) => {
    await mock.control({ captionMs: 100 });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.waitForTimeout(1500);
    await mock.captureFails();
  },
  "26-recording-notices": async (s, mock) => {
    await mock.control({ captionMs: 100, microphoneGone: true });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.waitForTimeout(1500);
    await mock.captureNotice({ kind: "lost", track: "system" });
    await mock.captureNotice({ kind: "interrupted", ms: 1_260_000 });
    await s.p.getByText("沒有錄到").waitFor();
  },
  "27-steps-skipped": async (s, mock) => {
    await mock.control({ stepMs: 100, skipped: ["minutes"] });
    await s.open("meeting/m-ready");
    await s.button("開始整理").click();
    await s.p.getByText("有些步驟沒有做").waitFor();
  },
  "25-no-start": async (s, mock) => {
    await mock.control({ noStart: true });
    await s.open("");
  },
  "23-backend-stopped": async (s, mock) => {
    await s.open("meeting/m-week");
    await s.id("lines").waitFor();
    await mock.control({ down: true });
    await s.p.getByText("背景服務停止了，正在重新連線").waitFor({ timeout: 15000 });
  },
};

const page = await servePage();
const browser = await BROWSERS[which]();
const jobs = [];
for (const colorScheme of ["light", "dark"]) {
  for (const [width, height] of [
    [1360, 860],
    [960, 600],
  ]) {
    jobs.push(async () => {
      const mock = await startMock();
      const s = await openPage(browser, page, mock, { colorScheme, viewport: { width, height } });
      for (const [name, prepare] of Object.entries(SCREENS)) {
        if (!name.includes(only)) continue;
        await mock.reset();
        try {
          await prepare(s, mock);
          await s.p.waitForTimeout(350);
        } catch (e) {
          console.log(`FAIL ${name} ${colorScheme} ${width}: ${String(e).split("\n")[0]}`);
        }
        await s.p.screenshot({ path: join(out, `${name}-${colorScheme}-${width}.png`) });
      }
      if (s.errors.length + s.outside.length > 0) console.log("page errors", s.errors, "outside requests", s.outside);
      await s.close();
      mock.close();
    });
  }
}
await Promise.all(jobs.map((run) => run()));
await browser.close();
await page.close();
console.log("done");
