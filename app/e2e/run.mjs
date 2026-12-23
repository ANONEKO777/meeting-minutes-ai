// Drives the built page the way a person does, against the mock.
//   npm run e2e -- [edge|webkit] [name filter]        (both browsers when none is named)
import assert from "node:assert/strict";
import { BROWSERS, needsClockSound, openPage, servePage, startMock } from "./lib.mjs";

const [which, only = ""] = process.argv.slice(2);
const names = which ? [which] : Object.keys(BROWSERS);

const line = (s, i) => s.p.locator(`[data-line='${i}']`);
/** Opens a line for writing. A part of the list that was never drawn has guessed heights, so what is scrolled to moves once more. A person is slower than that, and a press is not. */
const write = async (s, i) => {
  await line(s, i).evaluate(async (row) => {
    row.scrollIntoView({ block: "center" });
    const frame = () => new Promise(requestAnimationFrame);
    for (let still = 0, y = NaN; still < 5; await frame()) {
      const now = row.getBoundingClientRect().y;
      still = now === y ? still + 1 : 0;
      y = now;
    }
  });
  await line(s, i).locator(".said").dblclick();
};
const seconds = async (s) => {
  const [m, sec] = (await s.id("player-time").textContent()).split(" / ")[0].split(":").slice(-2).map(Number);
  return m * 60 + sec;
};
const tab = (s, name) => s.p.getByRole("tab", { name }).click();
const until = async (what, check, ms = 8000) => {
  const end = Date.now() + ms;
  let last;
  while (Date.now() < end) {
    try {
      if (await check()) return;
    } catch (e) {
      last = e;
    }
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error(`never happened: ${what}${last ? ` (${last})` : ""}`);
};
/** Playwright's WebKit says that it runs on a Mac, so the page shows and expects the Mac's key there. */
const onMac = (s) => s.p.evaluate(() => navigator.userAgent.includes("Mac OS X"));
/** Puts the cursor of the open text box after `at` characters, with keys. */
const caretTo = async (s, at) => {
  await s.p.keyboard.press("Home");
  for (let i = 0; i < at; i++) await s.p.keyboard.press("ArrowRight");
};
/** Writes the minutes again, from the menu, and waits for the end. */
const runAgain = async (s, press) => {
  await press();
  await s.p.locator(".rerun").waitFor();
  await s.p.locator(".rerun").waitFor({ state: "detached" });
};
const fromMenu = (s) => async () => {
  await s.id("more").click();
  await s.p.getByRole("menuitem", { name: "重新整理會議紀錄" }).click();
};
const remove = async (s, id) => {
  await s.id(`item-${id}`).hover();
  await s.id(`item-${id}`).getByRole("button", { name: "刪除" }).click();
  await s.id(`item-${id}`).waitFor({ state: "detached" });
};
/** The menu beside a name in the minutes. */
const termMenu = async (s, name) => {
  await tab(s, "會議紀錄");
  await s.p.getByRole("button", { name: `「${name}」的動作` }).click();
};
const playing = (s) => s.p.getByRole("button", { name: "暫停（空白鍵）" }).waitFor();

const LANES = {
  "import: pick, name, number of people, progress, transcript": async (s, mock) => {
    await mock.control({ stepMs: 400 });
    await s.id("import").click();
    await s.p.getByLabel("會議名稱").fill("行銷會議");
    await s.id("people").selectOption("4");
    await s.id("start-import").click();
    const row = s.p.locator(".meetings li", { hasText: "行銷會議" });
    await row.getByRole("progressbar").waitFor();
    await row.getByText("已整理").waitFor();
    await row.getByRole("link").click();
    await line(s, 0).waitFor();
    assert.match(await s.p.locator(".top").textContent(), /行銷會議.*6 分/);
  },
  "import: seven files at once all finish": async (s, mock) => {
    await mock.control({ stepMs: 150 });
    await s.id("meetings").waitFor();
    await s.p.evaluate(() => {
      const data = new DataTransfer();
      for (let i = 1; i <= 7; i++) data.items.add(new File(["x"], `錄音 ${i}.mp3`));
      window.dispatchEvent(new DragEvent("drop", { dataTransfer: data }));
    });
    await s.p.getByRole("dialog").getByText("匯入 7 個錄音檔").waitFor();
    await s.id("start-import").click();
    await until("all seven are done", async () => (await s.p.locator(".meetings li", { hasText: /錄音 \d.*已整理/ }).count()) === 7, 15000);
  },
  "import: drop, and files that are not sound": async (s) => {
    const drop = (name) =>
      s.p.evaluate((name) => {
        const data = new DataTransfer();
        data.items.add(new File(["x"], name));
        window.dispatchEvent(new DragEvent("drop", { dataTransfer: data }));
      }, name);
    await s.id("meetings").waitFor();
    await drop("簡報.pptx");
    await s.p.getByText("這不是錄音檔").waitFor();
    await drop("壞掉的.mp3");
    await s.id("start-import").click();
    await s.p.getByRole("dialog").getByText("這個檔案打不開").waitFor();
  },
  "record: choose, captions, scroll away and back, stop, process, transcript": async (s, mock) => {
    await mock.control({ captionMs: 50, stepMs: 700 });
    await s.id("new-recording").click();
    assert.equal(await s.p.getByRole("radio", { name: "Microsoft Teams" }).isChecked(), true);
    await s.id("microphone").selectOption({ label: "內建麥克風陣列" });
    await s.id("start-recording").click();
    const list = s.p.locator(".live");
    await until("captions fill the window", () => list.evaluate((el) => el.scrollHeight > el.clientHeight + 200));
    const fromEnd = () => list.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop);
    assert.ok((await fromEnd()) < 40, "follows the newest line");
    await s.p.locator(".caption", { hasText: "我方" }).first().waitFor();
    await s.p.locator(".caption", { hasText: "對方" }).first().waitFor();
    await list.hover();
    await s.p.mouse.wheel(0, -300);
    await s.id("to-newest").waitFor();
    const top = await list.evaluate((el) => el.scrollTop);
    await s.p.waitForTimeout(500);
    assert.equal(await list.evaluate((el) => el.scrollTop), top, "stays where the person scrolled");
    await s.id("to-newest").click();
    await until("back at the end", async () => (await fromEnd()) < 40);
    assert.match(await s.p.getByRole("meter", { name: "我方的音量" }).getAttribute("aria-valuenow"), /^0/);

    await s.p.getByRole("button", { name: "回到會議清單" }).click();
    await s.p.locator(".recording-bar").click();
    await s.id("stop-recording").click();
    await s.p.getByText("開會時的字幕").waitFor();
    await s.p.locator("button.caption-words").nth(3).click();
    await playing(s);
    await until("it plays from the caption", async () => (await seconds(s)) >= 9);
    await line(s, 0).waitFor({ timeout: 15000 });
  },
  "record: a scroll that comes together with a new caption is kept": async (s, mock) => {
    await mock.control({ captionMs: 50 });
    await s.id("new-recording").click();
    await s.id("start-recording").click();
    const list = s.p.locator(".live");
    await until("captions fill the window", () => list.evaluate((el) => el.scrollHeight > el.clientHeight + 400));
    // The page has drawn the caption but has not yet moved to it, nor heard of the scroll.
    const top = await list.evaluate(
      (el) =>
        new Promise((done) => {
          const seen = new MutationObserver(() => {
            seen.disconnect();
            el.scrollTop -= 300;
            done(el.scrollTop);
          });
          seen.observe(el, { childList: true, subtree: true });
        }),
    );
    await s.id("to-newest").waitFor();
    assert.equal(await list.evaluate((el) => el.scrollTop), top);
  },
  "record: the system says no, and the device fails": async (s, mock) => {
    await mock.control({ microphone: "unsupported", output: "unsupported", app: "unsupported" });
    await s.open("record");
    await s.p.getByText("這台電腦不支援錄音").waitFor();
    await mock.control({ microphone: "permission_refused", output: "permission_needed", app: "unsupported" });
    await s.open("record");
    await s.p.getByText("麥克風沒有開放").waitFor();
    await s.p.getByText("第一次錄音，系統會問你").waitFor();
    await s.p.getByText("不能只錄一個 App").waitFor();
    await mock.control({ microphone: "granted", output: "granted", app: "granted", startCaptureFails: true });
    await s.button("重新檢查").first().click();
    await s.p.getByRole("radio", { name: "Discord" }).check();
    await s.id("start-recording").click();
    await s.p.getByText("麥克風正被另一個程式獨占使用").waitFor();
    await s.p.getByRole("button", { name: "回到會議清單" }).click();
    await s.id("meetings").waitFor();
    assert.equal(await s.p.locator(".meetings li", { hasText: "會議錄音" }).count(), 0, "a recording that never began leaves nothing");
  },
  "record: no captions, and the backend stops": async (s, mock) => {
    await mock.control({ liveFails: true, captionMs: 100 });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.getByText("即時字幕沒有啟動，錄音照常進行").waitFor();
    await mock.control({ liveFails: false });
    await s.button("再試一次").click();
    await s.p.locator(".caption").nth(2).waitFor();
    await mock.control({ down: true });
    await s.p.getByText("背景服務停止了").waitFor({ timeout: 15000 });
    const clockThen = await s.id("rec-clock").textContent();
    await until("the clock goes on", async () => (await s.id("rec-clock").textContent()) !== clockThen);
    await mock.control({ down: false });
    await s.p.getByText("背景服務停止了").waitFor({ state: "detached" });
    const before = await s.p.locator(".caption").count();
    await until("captions go on", async () => (await s.p.locator(".caption").count()) > before);
    await s.id("stop-recording").click();
    await s.p.getByText("停止整理").waitFor();
  },
  "record: stopping works while the backend is down": async (s, mock) => {
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.locator(".caption").first().waitFor();
    await mock.control({ down: true });
    await s.p.getByText("背景服務停止了").waitFor({ timeout: 15000 });
    await s.id("stop-recording").click();
    await s.p.getByText("錄音已經存好").waitFor({ timeout: 3000 });
    await s.id("stop-recording").waitFor({ state: "detached" });
    await mock.control({ down: false });
    await s.p.getByText("背景服務停止了").waitFor({ state: "detached" });
    await s.p.locator(".meetings li", { hasText: "會議錄音" }).getByRole("button", { name: "開始整理" }).click();
    await until("it is being processed", async () => (await s.p.locator(".meetings li", { hasText: "會議錄音" }).getByText("開始整理").count()) === 0);
  },
  "record: a device goes and comes back, and the computer sleeps": async (s, mock) => {
    const notices = s.p.locator(".notice");
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.locator(".meter-source", { hasText: "Microsoft Teams" }).waitFor();
    assert.equal(await notices.count(), 0, "the chosen devices need no words");
    await mock.captureNotice({ kind: "lost", track: "system" });
    const lost = s.p.getByText("對方的聲音斷了，錄音還在進行");
    await lost.waitFor();
    await mock.captureNotice({ kind: "interrupted", ms: 20 * 60_000 });
    const slept = s.p.getByText("有 20 分沒有錄到");
    await slept.waitFor();
    await slept.waitFor({ state: "detached", timeout: 13_000 });
    assert.equal(await lost.count(), 1, "a lost source stays until it is back");
    await mock.captureNotice({ kind: "connected", track: "system", name: "喇叭（Realtek Audio）" });
    const back = s.p.getByText("對方的聲音現在錄的是「喇叭（Realtek Audio）」");
    await back.waitFor();
    assert.equal(await lost.count(), 0);
    await back.waitFor({ state: "detached", timeout: 13_000 });
    const clockThen = await s.id("rec-clock").textContent();
    await until("the clock goes on", async () => (await s.id("rec-clock").textContent()) !== clockThen);
    await s.id("stop-recording").click();
    await s.p.getByText("停止整理").waitFor();
  },
  "record: the chosen microphone is missing": async (s, mock) => {
    await mock.control({ microphoneGone: true });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.getByText("我方的聲音現在錄的是「內建麥克風陣列」").waitFor();
    assert.equal(await s.p.locator(".notice").count(), 1);
  },
  "record: the shell cannot go on, and stopping keeps the rest": async (s, mock) => {
    await s.open("record");
    await s.id("start-recording").click();
    await s.id("rec-clock").waitFor();
    await mock.captureFails();
    await s.p.getByRole("alert").getByText("磁碟空間不足").waitFor();
    const stopped = await s.id("rec-clock").textContent();
    await s.p.waitForTimeout(1300);
    assert.equal(await s.id("rec-clock").textContent(), stopped, "the clock stands still");
    await s.id("stop-recording").click();
    await s.p.getByText("停止整理").waitFor();
  },
  "record: a page loaded again finds the recording that is on": async (s, mock) => {
    await mock.control({ stepMs: 200, captionMs: 100 });
    await s.open("record");
    await s.id("start-recording").click();
    await s.p.getByText("大家好，聲音聽得到嗎？").first().waitFor();
    await s.p.reload();
    await s.id("stop-recording").waitFor();
    await s.p.getByText("大家好，聲音聽得到嗎？").first().waitFor();
    await s.id("stop-recording").click();
    await line(s, 0).waitFor();
  },
  "failure: the backend never starts, with the reason": async (s, mock) => {
    await mock.control({ noStart: true });
    await s.open("");
    await s.p.getByText("找不到背景服務的檔案").waitFor();
    await mock.control({ noStart: false });
    await s.id("meetings").waitFor();
  },
  "transcript: jump, current line, keys, selection": async (s) => {
    await s.open("meeting/m-week");
    await line(s, 12).locator(".said").click();
    await playing(s);
    await s.p.locator("[data-line='12'][aria-current]").waitFor();
    await until("the mark moves with the sound", async () => Number(await s.p.locator("[aria-current]").getAttribute("data-line")) > 12);
    await line(s, 13).focus();
    await s.p.keyboard.press(" ");
    await s.p.getByRole("button", { name: "播放（空白鍵）" }).waitFor();
    await s.p.keyboard.press("End");
    await until("the last line has the focus", () => s.p.evaluate(() => document.activeElement?.id === "line-619"));
    await s.p.keyboard.press("Enter");
    await s.p.locator("[data-line='619'][aria-current]").waitFor();
    assert.ok((await seconds(s)) > 44 * 60);
    await s.p.keyboard.press("ArrowUp");
    await until("the line above has the focus", () => s.p.evaluate(() => document.activeElement?.id === "line-618"));
  },
  "transcript: rename, change a line's speaker, merge": async (s, mock) => {
    await s.open("meeting/m-week");
    await s.id("speaker-s6").getByRole("button", { name: /說話者名稱/ }).click();
    await s.p.keyboard.type("志明");
    await s.p.keyboard.press("Enter");
    await s.p.locator(".line .who", { hasText: "志明" }).first().waitFor({ state: "attached" });
    assert.equal(await s.p.locator(".line .who", { hasText: "說話者 6" }).count(), 0);

    const who = line(s, 3).locator(".who");
    await line(s, 3).hover();
    await who.click();
    await s.p.getByRole("menuitemradio", { name: "淑芬" }).click();
    await until("the line has the new speaker", async () => (await who.textContent()) === "淑芬");

    await s.id("speaker-s2").getByRole("button", { name: /是同一人/ }).click();
    await s.p.getByRole("menuitem", { name: "雅婷" }).click();
    await s.id("confirm-merge").click();
    await s.id("speaker-s2").waitFor({ state: "detached" });
    await tab(s, "會議紀錄");
    assert.equal(await s.id("item-a1").getByLabel("負責人").inputValue(), "s1", "the action item follows the merge");
    await until("the backend has it all", async () => {
      const { transcript } = await mock.record("m-week");
      return transcript.speakers.find((x) => x.id === "s6").name === "志明" && transcript.utterances[3].speaker_id === "s5" && !transcript.speakers.some((x) => x.id === "s2");
    });
  },
  "transcript: edit text, cancel, and a save that fails": async (s, mock) => {
    await s.open("meeting/m-week");
    const said = line(s, 5).locator(".said");
    const old = await said.textContent();
    await said.dblclick();
    await s.p.getByLabel("這一句的文字").fill("改過的句子");
    await s.p.keyboard.press("Enter");
    await until("the text shows", async () => (await said.textContent()) === "改過的句子");
    await until("the backend has it", async () => (await mock.record("m-week")).transcript.utterances[5].text === "改過的句子");
    await until("the line has the focus again", () => s.p.evaluate(() => document.activeElement?.id === "line-5"));
    await s.p.keyboard.press("F2");
    await s.p.getByLabel("這一句的文字").fill("不要這個");
    await s.p.keyboard.press("Escape");
    assert.equal(await said.textContent(), "改過的句子");
    await said.dblclick();
    await s.p.getByLabel("這一句的文字").fill("存不進去");
    await s.p.keyboard.press("Enter");
    await s.p.getByRole("alert").getByText("磁碟滿了").waitFor();
    await until("the saved text is back", async () => (await said.textContent()) === "改過的句子");
    assert.notEqual(old, "改過的句子");
  },
  "transcript: cut a line in two, with the mouse and with the keyboard": async (s, mock) => {
    await s.open("meeting/m-week");
    const saved = async () => (await mock.record("m-week")).transcript.utterances;
    const [old] = (await saved()).slice(235, 236);
    const box = s.p.getByLabel("這一句的文字");
    const cut = s.p.getByRole("button", { name: /從這裡切成兩句/ });
    const enabled = async () => (await cut.getAttribute("aria-disabled")) === "false";

    await write(s, 235);
    await s.p.getByText("先把游標移到第二個人").waitFor();
    await cut.click({ force: true });
    assert.equal(await box.count(), 1, "a cut at the end does nothing, and the writing goes on");
    const { x, y } = await box.boundingBox();
    await s.p.mouse.click(x + 78, y + 12);
    await until("the button can be pressed", enabled);
    const at = await box.evaluate((el) => el.selectionStart);
    assert.ok(at > 2 && at < 8, `the press put the cursor inside: ${at}`);
    await cut.dblclick();
    await until("the backend has two lines", async () => (await saved()).length === 621);
    const [first, second] = (await saved()).slice(235, 237);
    assert.deepEqual([first.id, first.text + second.text, first.end_ms, second.end_ms], [old.id, old.text, second.start_ms, old.end_ms]);
    assert.equal(await box.count(), 0, "the second press opens nothing");
    await until("the second half has the focus", () => s.p.evaluate(() => document.activeElement?.id === "line-236"));

    await s.p.keyboard.press("s");
    await s.p.getByRole("menuitemradio", { name: "淑芬" }).click();
    await until("only the second half has the new speaker", async () => {
      const [a, b] = (await saved()).slice(235, 237);
      return a.speaker_id === old.speaker_id && b.speaker_id === "s5";
    });
    await line(s, 236).locator(".said").click();
    await playing(s);
    await s.p.locator("[data-line='236'][aria-current]").waitFor();
    assert.ok(Math.abs((await seconds(s)) - second.start_ms / 1000) < 2, "it plays from the cut");
    await s.p.getByRole("button", { name: "暫停（空白鍵）" }).click();

    await line(s, 10).focus();
    await s.p.keyboard.press("F2");
    await box.fill("好，先這樣。那我明天寄給你");
    await caretTo(s, 6);
    await s.p.keyboard.press((await onMac(s)) ? "Meta+Enter" : "Control+Enter");
    await until("the new words are cut", async () => (await saved()).slice(10, 12).map((u) => u.text).join("|") === "好，先這樣。|那我明天寄給你");
    assert.deepEqual([await line(s, 10).locator(".said").textContent(), await line(s, 11).locator(".said").textContent()], ["好，先這樣。", "那我明天寄給你"]);
    assert.equal((await saved()).length, 622);
  },
  "transcript: a decision about a cut line shows both halves": async (s, mock) => {
    await s.open("meeting/m-week");
    const { transcript, minutes } = await mock.record("m-week");
    const i = transcript.utterances.findIndex((u) => u.id === minutes.decisions[0].evidence[0]);
    await write(s, i);
    const box = s.p.getByLabel("這一句的文字");
    await box.fill("這版先不做。好，我同意");
    await caretTo(s, 6);
    await s.p.getByRole("button", { name: /從這裡切成兩句/ }).click();
    await tab(s, "會議紀錄");
    const sources = s.id("item-d1").getByRole("button", { name: /聽原話/ });
    await until("both halves are shown", async () => (await sources.count()) === 2);
    assert.match(await sources.nth(1).getAttribute("title"), /：好，我同意$/);
    await until("the backend agrees", async () => (await mock.record("m-week")).minutes.decisions[0].evidence.length === 2);
  },
  "transcript: join a line with the next one, with the mouse and with the keyboard": async (s, mock) => {
    await s.open("meeting/m-week");
    const lines = async () => (await mock.record("m-week")).transcript.utterances;
    const before = await lines();
    const speaker = (i) => before[i].speaker_id;
    const box = s.p.getByLabel("這一句的文字");
    const dialog = s.p.getByRole("dialog", { name: "和下一句合併？" });
    const focused = (i) => () => s.p.evaluate((id) => document.activeElement?.id === id, `line-${i}`);

    await write(s, 235);
    await box.fill("好 我來寫 API 文件");
    await caretTo(s, 7);
    await s.p.getByRole("button", { name: /從這裡切成兩句/ }).click();
    await until("the line is cut inside a word", async () => (await lines())[236].text === "PI 文件");
    await until("the second half has the focus", focused(236));
    await write(s, 235);
    await s.p.getByRole("button", { name: "和下一句合併：「PI 文件」" }).click();
    await until("the cut is taken back", async () => (await lines()).length === 620);
    assert.deepEqual((await lines())[235], { ...before[235], text: "好 我來寫 API 文件", origin: "user" });
    assert.equal(await line(s, 235).locator(".said").textContent(), "好 我來寫 API 文件");
    await until("the line has the focus", focused(235));

    const same = before.findIndex((u, i) => i > 235 && u.speaker_id === speaker(i + 1));
    for (let i = 235; i < same; i++) await s.p.keyboard.press("ArrowDown");
    await until("the arrows reach the line", focused(same));
    for (const key of ["Tab", "Tab", "Enter"]) await s.p.keyboard.press(key);
    await s.p.getByRole("menuitem", { name: /^和下一句合併：「/ }).waitFor();
    await s.p.keyboard.press("ArrowDown");
    await s.p.keyboard.press("Enter");
    await until("two lines of one person become one at once", async () => (await lines()).length === 619);
    assert.equal(await dialog.count(), 0);
    assert.deepEqual([(await lines())[same].id, (await lines())[same].end_ms], [before[same].id, before[same + 1].end_ms]);
    await until("the joined line has the focus", focused(same));

    const now = await lines();
    const twice = now.findIndex((u, i) => i > same && u.speaker_id === now[i + 1].speaker_id && u.speaker_id === now[i + 2].speaker_id);
    for (let i = same; i < twice; i++) await s.p.keyboard.press("ArrowDown");
    await until("the arrows reach the line", focused(twice));
    await write(s, twice);
    await s.p.getByRole("button", { name: /^和下一句合併：「/ }).dblclick();
    await until("two lines are one", async () => (await lines()).length === 618);
    await s.p.waitForTimeout(300);
    assert.deepEqual([(await lines()).length, await box.count(), await dialog.count()], [618, 0, 0], "a double press takes one line and opens nothing");

    const other = before.findIndex((u, i) => i > 9 && u.speaker_id && speaker(i + 1) && u.speaker_id !== speaker(i + 1));
    const open = async () => {
      await line(s, other).hover();
      await line(s, other).getByRole("button", { name: "這一句的動作" }).click();
      await s.p.getByRole("menuitem", { name: /^和下一句合併/ }).click();
      await dialog.getByText(/合併後整句都算「.+」說的/).waitFor();
    };
    await open();
    await s.p.keyboard.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.equal((await lines()).length, 618, "Enter alone joins nothing that two people said");
    await until("the line has the focus after cancelling", focused(other));
    await open();
    await s.id("confirm-join").click();
    await until("they are joined after a yes", async () => (await lines()).length === 617);
    assert.equal((await lines())[other].speaker_id, speaker(other));

    await line(s, 616).hover();
    await line(s, 616).getByRole("button", { name: "這一句的動作" }).click();
    assert.equal(await s.p.getByRole("menuitem", { name: "和下一句合併" }).isDisabled(), true, "the last line has no next one");
  },
  "transcript: a decision about a line that is joined points at the kept one": async (s, mock) => {
    await s.open("meeting/m-week");
    const { transcript, minutes } = await mock.record("m-week");
    const i = transcript.utterances.findIndex((u) => u.id === minutes.decisions[0].evidence[0]) - 1;
    await line(s, i).hover();
    await line(s, i).getByRole("button", { name: "這一句的動作" }).click();
    await s.p.getByRole("menuitem", { name: /^和下一句合併/ }).click();
    if (transcript.utterances[i].speaker_id !== transcript.utterances[i + 1].speaker_id) await s.id("confirm-join").click();
    await until("the backend has it", async () => (await mock.record("m-week")).minutes.decisions[0].evidence[0] === transcript.utterances[i].id);
    await tab(s, "會議紀錄");
    const sources = s.id("item-d1").getByRole("button", { name: /聽原話/ });
    assert.equal(await sources.count(), 1);
    assert.ok((await sources.getAttribute("title")).includes(transcript.utterances[i].text));
  },
  "transcript: search": async (s) => {
    await s.open("meeting/m-week");
    await s.id("lines").waitFor();
    const mac = await onMac(s);
    assert.match(await s.id("search").getAttribute("placeholder"), mac ? /⌘F/ : /Ctrl\+F/);
    await s.p.keyboard.press(mac ? "Meta+f" : "Control+f");
    await s.p.keyboard.type("kubernetes");
    await until("hits are counted", async () => /^1 \/ \d+$/.test(await s.id("hits").textContent()));
    await s.p.keyboard.press("Enter");
    assert.match(await s.id("hits").textContent(), /^2 \//);
    await until("the hit is in view", () => s.p.locator(".found mark").evaluate((el) => el.getBoundingClientRect().top > 100 && el.getBoundingClientRect().bottom < innerHeight - 68));
    await s.p.keyboard.press("Escape");
    assert.equal(await s.p.locator("mark").count(), 0);
  },
  "transcript: far jumps in three hours land in view, and the place is kept": async (s) => {
    await s.open("meeting/m-long");
    const inView = (i) => () =>
      line(s, i).evaluate((el) => {
        const box = el.getBoundingClientRect();
        const list = document.querySelector(".lines").getBoundingClientRect();
        return box.top >= list.top && box.bottom <= list.bottom;
      });
    await line(s, 0).focus();
    await s.p.keyboard.press("End");
    await until("the last line is in view", inView(3999));
    await s.p.locator(".track input:enabled").waitFor();
    await s.p.getByRole("slider", { name: "播放位置" }).focus();
    await s.p.keyboard.press("End");
    await s.p.keyboard.press("Home");
    for (let i = 0; i < 40; i++) await s.p.keyboard.press("PageDown");
    await until("the playing line is in view after 40 minutes", async () => {
      const i = Number(await s.p.locator("[aria-current]").getAttribute("data-line"));
      return i > 850 && i < 950 && (await inView(i)());
    });
    const at = Number(await s.p.locator("[aria-current]").getAttribute("data-line"));
    await tab(s, "發言統計");
    await tab(s, "逐字稿");
    await until("the place is kept", inView(at));
  },
  "minutes: sources, edit, add, delete, undo, status": async (s, mock) => {
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    const saved = async () => (await mock.record("m-week")).minutes;
    await s.id("item-d1").getByRole("button", { name: /聽原話/ }).click();
    await playing(s);
    await until("it plays the source", async () => Math.abs((await seconds(s)) - 18 * 60 - 53) < 4);

    await s.id("item-d1").getByRole("button", { name: /^內容/ }).click();
    await s.p.getByRole("textbox", { name: "內容" }).fill("匯出功能確定不做");
    await s.p.keyboard.press("Enter");
    await until("the decision is saved as the person's", async () => (await saved()).decisions.some((d) => d.text === "匯出功能確定不做" && d.origin === "user" && d.evidence.length === 1));

    await s.button("加一項待辦").click();
    await s.p.getByRole("textbox", { name: "加一項待辦" }).fill("寄會議紀錄給大家");
    await s.p.keyboard.press("Enter");
    await until("the new action item has the playing line as its source", async () => (await saved()).action_items.some((a) => a.text === "寄會議紀錄給大家" && a.evidence.length === 1));

    await s.id("item-a1").getByLabel("狀態").selectOption("done");
    await s.id("item-a1").getByLabel("負責人").selectOption({ label: "怡君" });
    await s.id("item-a2").getByRole("button", { name: /^期限/ }).click();
    await s.p.getByRole("textbox", { name: "期限" }).fill("月底");
    await s.p.keyboard.press("Enter");
    await s.id("item-a2").getByLabel("負責人").selectOption({ label: "別人…" });
    await s.p.getByRole("textbox", { name: "負責人" }).fill("法務");
    await s.p.keyboard.press("Enter");
    await until("status, owner and due are saved", async () => {
      const { action_items: a } = await saved();
      return a[0].status === "done" && a[0].owner === "s3" && a[1].due === "月底" && a[1].owner === null && a[1].owner_text === "法務";
    });

    await s.id("item-d3").hover();
    await s.id("item-d3").getByRole("button", { name: "刪除" }).click();
    await until("the decision is gone", async () => (await saved()).decisions.length === 2);
    await s.button("復原").click();
    await until("the decision is back", async () => (await saved()).decisions.length === 3);

    await s.p.getByRole("complementary", { name: "專有名詞" }).getByRole("button", { name: /^API/ }).click();
    await until("the term is searched", async () => (await s.id("search").inputValue()) === "API");
  },
  "minutes: what was deleted stays away after another run, and can be put back": async (s, mock) => {
    await mock.control({ stepMs: 300 });
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    for (const id of ["d1", "a2", "q1", "p0a"]) await remove(s, id);
    await runAgain(s, fromMenu(s));
    await s.id("item-d2").waitFor();
    for (const id of ["d1", "a2", "q1", "p0a"]) assert.equal(await s.id(`item-${id}`).count(), 0, `${id} is still gone`);
    await s.p.reload();
    await tab(s, "會議紀錄");
    await s.p.getByText("刪除過的 4 項").focus();
    await s.p.keyboard.press(" ");
    await s.id("deleted-d1").getByRole("button", { name: /聽原話/ }).click();
    await playing(s);
    await s.id("deleted-d1").getByRole("button", { name: /^放回/ }).click();
    await s.id("deleted-p0a").getByRole("button", { name: /^放回/ }).click();
    await s.p.getByText("刪除過的 2 項").waitFor();
    await until("both are back in the order they were said, as the model's", async () => {
      const { decisions, chapters } = (await mock.record("m-week")).minutes;
      return decisions.map((d) => d.id + d.origin).join() === "d2model,d1model,d3model" && chapters[0].points[0].id === "p0a";
    });
    await runAgain(s, fromMenu(s));
    await s.id("item-d1").waitFor();
  },
  "minutes: undo takes a delete off the record and leaves later changes": async (s, mock) => {
    await mock.control({ stepMs: 200 });
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    const saved = async () => (await mock.record("m-week")).minutes;
    const before = await saved();
    await remove(s, "d2");
    await until("it is on the record", async () => (await saved()).removed.decisions.length === 1);
    await s.button("復原").click();
    await until("all is as before", async () => JSON.stringify(await saved()) === JSON.stringify(before));
    await remove(s, "d3");
    await s.id("item-a1").getByLabel("狀態").selectOption("done");
    await s.button("復原").click();
    await s.id("item-d3").waitFor();
    await until("the later change stays", async () => {
      const { decisions, action_items, removed } = await saved();
      return decisions.map((d) => d.id).join() === "d1,d2,d3" && action_items[0].status === "done" && removed.decisions.length === 0;
    });
    assert.equal(await s.p.getByText(/^刪除過的/).count(), 0);
    await runAgain(s, fromMenu(s));
    await s.id("item-d3").waitFor();
  },
  "minutes: a proposal becomes a decision or a task, stays so after another run, and can be undone": async (s, mock) => {
    await mock.control({ stepMs: 200 });
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    const saved = async () => (await mock.record("m-week")).minutes;
    const before = await saved();
    const turn = (id, name) => s.id(`item-${id}`).getByRole("button", { name: new RegExp(`^改成${name}：`) }).click();

    await turn("r1", "決議");
    await s.p.locator("#m-decisions").getByTestId("item-r1").waitFor();
    await until("the backend has it, as the person's and with its source", async () => {
      const { decisions, proposals } = await saved();
      const [mine] = decisions.filter((d) => d.id === "r1");
      return mine.origin === "user" && mine.evidence.join() === before.proposals[0].evidence.join() && proposals.length === 2;
    });
    await s.button("復原").click();
    await until("all is as before, and the model's", async () => JSON.stringify(await saved()) === JSON.stringify(before));

    await turn("r1", "決議");
    await turn("r2", "待辦");
    await s.p.locator("#m-actions").getByTestId("item-r2").getByLabel("負責人").selectOption({ label: "怡君" });
    await until("the task has an owner", async () => (await saved()).action_items.find((x) => x.id === "r2")?.owner === "s3");
    await runAgain(s, fromMenu(s));
    await s.p.locator("#m-decisions").getByTestId("item-r1").waitFor();
    await s.p.locator("#m-actions").getByTestId("item-r2").waitFor();
    assert.deepEqual((await saved()).proposals.map((x) => x.id), ["r3"]);
    assert.equal(await s.id("item-r1").count(), 1);
    await tab(s, "心智圖");
    await s.id("node-r1").waitFor();
    assert.equal(await s.id("node-r3").count(), 0, "a proposal is not in the mind map");
  },
  "minutes: a long list of proposals stays short, and the keyboard goes through it": async (s, mock) => {
    await mock.control({ stepMs: 200, proposals: 15 });
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    await runAgain(s, fromMenu(s));
    const rows = s.p.locator("#m-proposals .item");
    await until("only the first ones show", async () => (await rows.count()) === 4);
    await s.button("看 15 項沒看到決定的提議").click();
    await until("the list is in view", () => s.p.locator("#m-proposals").evaluate((el) => el.getBoundingClientRect().top < innerHeight / 2));
    await s.id("item-r1").getByRole("button", { name: /^改成決議/ }).focus();
    for (const id of ["r2", "r3"]) {
      await s.p.keyboard.press("Enter");
      await until(`${id} has the focus`, () => s.p.evaluate((id) => document.activeElement?.closest("li")?.dataset.testid === `item-${id}` && document.activeElement.dataset.turn === "decisions", id));
    }
    await until("both are decisions", async () => (await mock.record("m-week")).minutes.decisions.length === 5);
    assert.equal(await rows.count(), 4, "the next ones move up");
    await s.button("看其他 9 項").click();
    assert.equal(await rows.count(), 13);
    await remove(s, "r15");
    await runAgain(s, fromMenu(s));
    await until("the deleted one stays away", async () => (await rows.count()) === 12);
    await s.p.getByText("刪除過的 1 項").click();
    await s.id("deleted-r15").getByRole("button", { name: /^放回/ }).click();
    await until("it is a proposal again", async () => (await mock.record("m-week")).minutes.proposals.at(-1).id === "r15");
    await mock.control({ proposals: 0 });
    await s.id("item-r15").getByRole("button", { name: /^內容/ }).click();
    await s.p.getByRole("textbox", { name: "內容" }).fill("週報改成三行");
    await s.p.keyboard.press("Enter");
    await runAgain(s, fromMenu(s));
    await until("only the one the person has changed is left", async () => (await rows.count()) === 1 && (await rows.textContent()).includes("週報改成三行"));
    await remove(s, "r15");
    await s.p.locator("#m-proposals").waitFor({ state: "detached" });
  },
  "minutes: a decision becomes a task and back": async (s, mock) => {
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    const saved = async () => (await mock.record("m-week")).minutes;
    const before = await saved();
    await s.id("item-d3").hover();
    await s.id("item-d3").getByRole("button", { name: "改成待辦" }).click();
    await s.p.locator("#m-actions").getByTestId("item-d3").waitFor();
    await s.id("item-a1").hover();
    await s.id("item-a1").getByRole("button", { name: "改成決議" }).click();
    await s.p.getByText("負責人和期限不會保留").waitFor();
    await until("each is in the other list", async () => {
      const { decisions, action_items } = await saved();
      return decisions.map((x) => x.id).join() === "a1,d1,d2" && action_items.some((x) => x.id === "d3" && x.origin === "user");
    });
    await s.id("item-d1").hover();
    await s.button("復原").click();
    await until("the task has its owner and date again", async () => JSON.stringify((await saved()).action_items.find((x) => x.id === "a1")) === JSON.stringify(before.action_items[0]));
    assert.ok((await saved()).action_items.some((x) => x.id === "d3"), "the change before that stays");
  },
  "minutes: a part that failed leads to the transcript and to another run": async (s, mock) => {
    await mock.control({ stepMs: 300, gaps: [[0, 90_000], [600_000, 900_000]] });
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    assert.equal(await s.p.getByRole("heading", { name: "沒有整理成功的部分" }).count(), 0);
    await runAgain(s, fromMenu(s));
    const { utterances } = (await mock.record("m-week")).transcript;
    for (const [name, ms] of [["看 0:00 的逐字稿", 0], ["看 10:00 的逐字稿", 600_000]]) {
      await tab(s, "逐字稿");
      await s.id("search").fill("Kubernetes");
      await tab(s, "會議紀錄");
      await s.p.getByRole("button", { name }).click();
      const i = utterances.findLastIndex((u) => u.start_ms <= ms);
      await s.p.locator(`[data-line='${i}'][aria-current]`).waitFor();
      await until("the line is in view", () => line(s, i).evaluate((el) => el.getBoundingClientRect().top > 100 && el.getBoundingClientRect().bottom < innerHeight - 68));
      assert.equal(await s.p.getByRole("button", { name: "播放（空白鍵）" }).count(), 1, "reading makes no sound");
    }
    await tab(s, "心智圖");
    await s.id("node-gap-600000").waitFor();
    await tab(s, "會議紀錄");
    await s.p.getByRole("button", { name: "從 10:00 播放沒有整理成功的部分" }).click();
    await playing(s);
    await mock.control({ gaps: [] });
    await runAgain(s, () => s.p.locator("#m-gaps").getByRole("button", { name: "重新整理會議紀錄" }).click());
    await s.p.locator("#m-gaps").waitFor({ state: "detached" });
  },
  "minutes: they are called a draft, and one press plays the source of any item": async (s) => {
    await s.open("meeting/m-week");
    await tab(s, "會議紀錄");
    assert.equal(await s.p.getByText("這是電腦上的模型寫的草稿，可能有錯").count(), 1);
    const items = s.p.locator(".minutes-main .item");
    assert.ok((await items.count()) > 15);
    for (const item of await items.all()) assert.ok((await item.getByRole("button", { name: /聽原話/ }).count()) > 0);
    await s.id("item-a3").getByRole("button", { name: /聽原話/ }).click();
    await playing(s);
    await until("it plays that place", async () => Math.abs((await seconds(s)) - 0.76 * 45 * 60) < 6);
  },
  "names: paste a list in the settings, and one that does not fit": async (s, mock) => {
    await s.open("settings");
    const box = s.id("names");
    await until("the kept list shows", async () => (await box.inputValue()) === "雅婷\n柏翰");
    await box.fill("陳柏翰、林郁婷, Jira\r\nGrafana\n\n陳柏翰");
    await s.p.getByText("還沒儲存").waitFor();
    await s.id("save-names").click();
    await s.p.getByText("已儲存 4 個詞").waitFor();
    assert.equal(await box.inputValue(), "陳柏翰\n林郁婷\nJira\nGrafana");
    await box.fill("陳柏翰\n林");
    await s.p.getByRole("heading", { name: "詞彙表" }).click();
    await s.p.getByRole("alert").getByText("「林」只有一個字").waitFor();
    assert.equal(await box.inputValue(), "陳柏翰\n林", "what was typed is still there");
    assert.equal(await s.id("names-state").textContent(), "還沒儲存");
    assert.deepEqual(await mock.terms(), ["陳柏翰", "林郁婷", "Jira", "Grafana"]);
    await s.p.reload();
    await until("the kept list is back", async () => (await box.inputValue()).endsWith("Grafana"));
    assert.equal(await s.p.getByText("不會參考詞彙表").count(), 0);
    await mock.control({ usesTerms: false });
    await s.p.reload();
    await s.p.getByText("（Whisper）不會參考詞彙表").waitFor();
  },
  "names: add one from the minutes, which starts nothing": async (s, mock) => {
    await s.open("meeting/m-week");
    await termMenu(s, "Kubernetes");
    await s.p.getByRole("menuitem", { name: "加進詞彙表" }).click();
    await s.p.getByText("已把「Kubernetes」加進詞彙表。下一次錄音").waitFor();
    assert.deepEqual(await mock.terms(), ["雅婷", "柏翰", "Kubernetes"]);
    await termMenu(s, "Kubernetes");
    assert.equal(await s.p.getByRole("menuitem", { name: "已經在詞彙表裡" }).isDisabled(), true);
    assert.equal((await mock.record("m-week")).job, null);
  },
  "names: correct a misheard one everywhere, and undo": async (s, mock) => {
    await s.open("meeting/m-week");
    const saved = () => mock.record("m-week");
    const before = await saved();
    const wrong = before.transcript.utterances.filter((u) => u.text.includes("冠羽")).length;
    assert.ok(wrong > 3);
    await termMenu(s, "冠羽");
    await s.p.getByRole("menuitem", { name: "更正聽錯的字…" }).click();
    assert.equal(await s.id("correct-all").isDisabled(), true);
    await s.id("right-name").fill("冠宇");
    await until("the count shows", async () => (await s.id("correct-count").textContent()) === `會改逐字稿 ${wrong} 句、會議紀錄 1 處。`);
    assert.equal(await s.p.locator(".changes ins").first().textContent(), "冠宇");
    await s.p.keyboard.press("Enter");
    await s.p.getByText("已把「冠羽」都改成「冠宇」，也加進詞彙表").waitFor();
    await until("it is right everywhere", async () => {
      const { transcript, minutes, job } = await saved();
      return !JSON.stringify([transcript, minutes]).includes("冠羽") && minutes.summary.includes("冠宇") && minutes.terms.some((t) => t.text === "冠宇") && job === null;
    });
    assert.deepEqual(await mock.terms(), ["雅婷", "柏翰", "冠宇"]);
    await s.p.locator(".summary", { hasText: "冠宇" }).waitFor();
    await s.id("item-a1").getByLabel("狀態").selectOption("done");
    await s.button("復原").click();
    await until("the name is as it was, and the later change stays", async () => {
      const { transcript, minutes } = await saved();
      const [a1, ...rest] = minutes.action_items;
      return JSON.stringify({ transcript, minutes: { ...minutes, action_items: [{ ...a1, status: "open", origin: "model" }, ...rest] } }) === JSON.stringify({ transcript: before.transcript, minutes: before.minutes }) && a1.status === "done";
    });
    await until("the list is as it was", async () => (await mock.terms()).join() === "雅婷,柏翰");
  },
  "names: correct what a search found, and a name that does not fit the list": async (s, mock) => {
    await s.open("meeting/m-week");
    await s.id("search").fill("冠羽");
    await s.button("全部更正…").click();
    await s.id("right-name").fill("宇");
    await s.id("correct-all").click();
    await s.p.getByRole("alert").getByText("只有一個字").waitFor();
    assert.ok(JSON.stringify((await mock.record("m-week")).transcript).includes("冠羽"), "nothing changed yet");
    await s.id("right-name").fill("冠宇");
    await s.p.getByRole("checkbox", { name: /加進詞彙表/ }).uncheck();
    await s.id("correct-all").click();
    await until("the search shows the right name", async () => (await s.id("search").inputValue()) === "冠宇" && /^1 \/ \d+$/.test(await s.id("hits").textContent()));
    assert.deepEqual(await mock.terms(), ["雅婷", "柏翰"]);
    await s.p.getByRole("button", { name: "回到會議清單" }).click();
    await s.id("meetings").waitFor();
    assert.equal(await s.button("復原").count(), 0, "the undo goes away with its meeting");
  },
  "names: a speaker's name is offered to the list, where the model uses it": async (s, mock) => {
    const name = async (text) => {
      await s.id("speaker-s6").getByRole("button", { name: /說話者名稱/ }).click();
      await s.p.getByRole("textbox", { name: "說話者名稱" }).fill(text);
      await s.p.keyboard.press("Enter");
      await s.id("speaker-s6").getByText(text).waitFor();
    };
    await s.open("meeting/m-week");
    await name("志明");
    await s.button("加進詞彙表").click();
    await until("it is on the list", async () => (await mock.terms()).includes("志明"));
    await mock.control({ usesTerms: false });
    await s.open("meeting/m-week");
    await name("志玲");
    assert.equal(await s.button("加進詞彙表").count(), 0);
  },
  "names: an old meeting is heard again only when a person asks": async (s, mock) => {
    await mock.control({ stepMs: 100 });
    await s.open("meeting/m-week");
    await s.id("more").click();
    await s.p.getByRole("menuitem", { name: "用詞彙表重新辨識…" }).click();
    await runAgain(s, () => s.id("confirm-listen").click());
    await mock.control({ usesTerms: false });
    await s.open("meeting/m-week");
    await s.id("more").click();
    await s.p.getByRole("menuitem", { name: "重新整理會議紀錄" }).waitFor();
    assert.equal(await s.p.getByRole("menuitem", { name: /詞彙表/ }).count(), 0);
  },
  "mind map: jump, points, SVG and PNG": async (s, mock) => {
    await s.open("meeting/m-week");
    await tab(s, "心智圖");
    await s.id("node-d1").click();
    await playing(s);
    await until("it plays the source", async () => Math.abs((await seconds(s)) - 18 * 60 - 53) < 4);
    await s.id("map-svg").click();
    await s.p.getByText("已經匯出心智圖").waitFor();
    await s.id("map-png").click();
    await until("both files are saved", async () => (await mock.saved()).length === 2, 15000);
    const [svg, png] = await mock.saved();
    const text = Buffer.from(svg.bytes).toString("utf8");
    assert.equal(svg.name, "產品週會 心智圖.svg");
    assert.ok(text.includes("匯出功能延到下一版") && !text.includes("var(") && !text.includes("class="), "the file needs no style sheet");
    const bytes = Buffer.from(png.bytes);
    assert.equal(bytes.toString("latin1", 1, 4), "PNG");
    const colours = await s.p.evaluate(async (data) => {
      const image = await createImageBitmap(new Blob([new Uint8Array(data)], { type: "image/png" }));
      const canvas = Object.assign(document.createElement("canvas"), { width: image.width, height: image.height });
      const context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      const { data: px } = context.getImageData(0, 0, image.width, image.height);
      const seen = new Set();
      for (let i = 0; i < px.length; i += 4) seen.add((px[i] << 16) | (px[i + 1] << 8) | px[i + 2]);
      return { width: image.width, count: seen.size, white: seen.has(0xffffff) };
    }, png.bytes);
    assert.ok(colours.width > 1500 && colours.count > 50 && colours.white, `the picture is drawn: ${JSON.stringify(colours)}`);
    await s.p.getByLabel("顯示討論重點").uncheck();
    await s.id("node-p1a").waitFor({ state: "detached" });
  },
  "statistics: labelled as an estimate": async (s) => {
    await s.open("meeting/m-week");
    await tab(s, "發言統計");
    await s.p.getByText("估計值").waitFor();
    const shares = (await s.p.locator(".bar").allTextContents()).map((x) => Number.parseInt(x, 10));
    assert.ok(Math.abs(shares.reduce((a, b) => a + b, 0) - 100) <= 3, String(shares));
  },
  "export: files, copy, and a disk that refuses": async (s, mock) => {
    await s.open("meeting/m-week");
    for (const name of ["會議紀錄（Word）", "字幕（SRT）"]) {
      await s.id("export").click();
      await s.p.getByRole("menuitem", { name }).click();
      await s.p.getByText("已經匯出").waitFor();
    }
    await until("two files", async () => (await mock.saved()).length === 2);
    assert.deepEqual((await mock.saved()).map((f) => f.name), ["產品週會.docx", "產品週會.srt"]);
    await mock.control({ saveFails: true });
    await s.id("export").click();
    await s.p.getByRole("menuitem", { name: "會議紀錄（Markdown）" }).click();
    await s.p.getByRole("alert").getByText("檔案存不進去").waitFor();
  },
  "process: steps without a model are named, and a page opened midway follows on": async (s, mock) => {
    await mock.control({ stepMs: 500, skipped: ["minutes"] });
    await s.open("meeting/m-ready");
    await s.button("開始整理").click();
    await s.p.getByText("停止整理").waitFor();
    await s.p.reload();
    await s.p.getByText(/已完成 \d+%/).waitFor();
    await s.p.getByText("有些步驟沒有做：「整理會議紀錄」").waitFor();
    await tab(s, "會議紀錄");
    await s.p.getByText("還沒有會議紀錄").waitFor();
    await s.p.reload();
    await s.p.getByText("有些步驟沒有做：「整理會議紀錄」").waitFor();
  },
  "failure: a job fails, says why, and goes on; stop a job": async (s, mock) => {
    await mock.control({ failAt: "asr", stepMs: 300 });
    await s.open("meeting/m-ready");
    await s.button("開始整理").click();
    await s.p.getByText("記憶體不夠").waitFor();
    await s.p.reload();
    await s.p.getByText("記憶體不夠").waitFor();
    await mock.control({ stepMs: 1500 });
    await s.id("again").click();
    await s.id("cancel-job").click();
    await s.p.getByText("這場會議還沒整理").waitFor();
    await mock.control({ stepMs: 200 });
    await s.button("開始整理").click();
    await line(s, 0).waitFor();
  },
  "failure: the backend stops and comes back": async (s, mock) => {
    await s.open("meeting/m-week");
    await line(s, 0).waitFor();
    await mock.control({ down: true });
    await s.p.getByText("背景服務停止了，正在重新連線").waitFor({ timeout: 15000 });
    assert.equal(await s.id("export").isDisabled(), true);
    await mock.control({ down: false });
    await s.p.getByText("背景服務停止了，正在重新連線").waitFor({ state: "detached" });
    await line(s, 2).locator(".said").click();
    await playing(s);
  },
  "meetings: rename, delete, an interrupted recording": async (s, mock) => {
    await mock.control({ stepMs: 200 });
    await s.id("meeting-m-cut").getByRole("button", { name: "開始整理" }).click();
    await s.id("meeting-m-cut").getByText("已整理").waitFor();
    await s.id("meeting-m-cut").getByRole("button", { name: /其他動作/ }).click();
    await s.p.getByRole("menuitem", { name: "改名稱" }).click();
    await s.p.getByRole("dialog").getByLabel("名稱").fill("供應商報價");
    await s.p.keyboard.press("Enter");
    await s.id("meeting-m-cut").getByText("供應商報價").waitFor();
    await s.id("meeting-m-cut").getByRole("button", { name: /其他動作/ }).click();
    await s.p.getByRole("menuitem", { name: "刪除會議" }).click();
    await s.id("confirm-delete").click();
    await s.id("meeting-m-cut").waitFor({ state: "detached" });
    await mock.control({ empty: true });
    await s.open("");
    await s.p.getByText("還沒有會議").waitFor();
  },
  "first start: download, then update from the settings": async (s, mock) => {
    await mock.control({ setup: "missing", stepMs: 500 });
    await s.open("");
    await s.p.getByText("第一次使用").waitFor();
    await s.id("download").click();
    await s.id("downloading").waitFor();
    await s.p.reload();
    await s.id("downloading").waitFor();
    await s.id("setup-done").click();
    await s.id("open-settings").click();
    await s.id("update-check").click();
    await s.p.getByText("0.2.0").waitFor();
    await mock.control({ update: "failed" });
    await s.open("settings");
    await s.id("update-check").click();
    await s.p.getByText("連不到更新伺服器").waitFor();
  },
};

const page = await servePage();
let failed = 0;
for (const name of names) {
  const browser = await BROWSERS[name]();
  const probe = await startMock();
  const clockSound = await needsClockSound(name, browser, probe);
  probe.close();
  if (clockSound) console.log(`NOTE ${name} cannot load sound on this computer now, so the lanes play by the clock and its own player is not tested`);
  const todo = Object.entries(LANES).filter(([lane]) => lane.includes(only));
  const worker = async () => {
    const mock = await startMock();
    for (let next = todo.shift(); next; next = todo.shift()) {
      const [lane, run] = next;
      await mock.reset();
      const s = await openPage(browser, page, mock, { clockSound });
      try {
        await run(s, mock);
        assert.deepEqual(s.errors, [], "errors in the page");
        assert.deepEqual(s.outside, [], "requests to other computers");
        console.log(`PASS ${name} ${lane}`);
      } catch (e) {
        failed++;
        console.log(`FAIL ${name} ${lane}\n     ${String(e.stack ?? e).split("\n").slice(0, 6).join("\n     ")}`);
        await s.p.screenshot({ path: `dist-mock/fail-${name}-${lane.replace(/\W+/g, "-")}.png` }).catch(() => undefined);
      }
      await s.close();
    }
    mock.close();
  };
  await Promise.all([worker(), worker(), worker()]);
  await browser.close();
}
await page.close();
console.log(failed === 0 ? "ALL PASS" : `${failed} FAILED`);
process.exit(failed === 0 ? 0 : 1);
