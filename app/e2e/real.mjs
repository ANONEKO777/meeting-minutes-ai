// Drives the real window, page and backend together over CDP. Windows only, from a debug build.
//   node e2e/real.mjs <exe> <wav, 16 kHz mono> <new data folder> <folder for pictures> [people]
// `people` is how many speak in the sound, or `auto` to let the app count them. The default is 1.
// What MMA_SHARED_DATA lacks is downloaded through the first page.
// Run it inside scripts/model_slot.py. MMA_SHARED_DATA names the data folder that has the models.
// The recorder writes that same sound, so no microphone and no output of the computer is opened.
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { basename, extname, join, resolve } from "node:path";
import { chromium } from "playwright-core";

const [exe, sound, data, pictures] = process.argv.slice(2, 6).map((p) => resolve(p));
const people = process.argv[6] ?? "1";
const PORT = 9348;
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const ps = (script) => execFileSync("pwsh", ["-NoProfile", "-Command", script], { encoding: "utf8" }).trim();

assert.ok(process.env.MMA_SHARED_DATA, "MMA_SHARED_DATA is not set");
assert.ok(!existsSync(data), "the data folder must be new");
mkdirSync(pictures, { recursive: true });
const wav = readFileSync(sound);
const samples = join(pictures, "sound.pcm");
writeFileSync(samples, wav.subarray(wav.indexOf("data", 12, "latin1") + 8));

async function until(what, check, ms = 20_000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(100)) {
    const value = await check();
    if (value) return value;
  }
  throw new Error(`timed out: ${what}`);
}

function family(root) {
  const all = JSON.parse(ps("ConvertTo-Json -Compress @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,@{n='Born';e={[string]$_.CreationDate.Ticks}})"));
  const found = [];
  for (const queue = [root]; queue.length; ) {
    const parent = queue.shift();
    for (const p of all) if (p.ParentProcessId === parent && !found.includes(p)) found.push(p), queue.push(p.ProcessId);
  }
  return { found, stillThere: (members) => members.filter((m) => all.some((p) => p.ProcessId === m.ProcessId && p.Born === m.Born)) };
}

const child = spawn(exe, [], {
  env: {
    ...process.env,
    MMA_USER_DATA: data,
    MMA_STAND_IN_CAPTURE: samples,
    MMA_EXPORT_DIR: data,
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${PORT} --mute-audio --autoplay-policy=no-user-gesture-required`,
  },
  stdio: ["ignore", "inherit", "inherit"],
});

let page;
let shots = 0;
const shot = (name) => page.screenshot({ path: join(pictures, `${++shots}-${name}.png`) });
const step = (text) => console.log(`${(performance.now() / 1000).toFixed(1).padStart(6)} s  ${text}`);
const seconds = async () => (await page.getByTestId("player-time").textContent()).split(" / ")[0].split(":").reduce((all, part) => all * 60 + Number(part), 0);

async function drive() {
  const browser = await until("devtools", () => chromium.connectOverCDP(`http://127.0.0.1:${PORT}`).catch(() => null));
  page = await until("the page", () => browser.contexts()[0]?.pages().find((p) => p.url().includes("tauri")));
  page.setDefaultTimeout(20_000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));

  await page.getByTestId("new-recording").or(page.getByTestId("setup-later")).or(page.getByTestId("setup-done")).first().waitFor();
  await shot("first-start");
  if (await page.getByTestId("download").count()) {
    step(await page.getByTestId("download").textContent());
    await page.getByTestId("download").click();
    await page.getByTestId("setup-done").waitFor({ timeout: 2_400_000 });
    step("the download is installed");
    await shot("downloaded");
    await page.getByTestId("setup-done").click();
  }
  await page.getByTestId("import").waitFor();
  step("the page found the backend");

  await page.evaluate(
    (path) =>
      window.__TAURI_INTERNALS__.invoke("plugin:event|emit_to", {
        target: { kind: "Webview", label: "main" },
        event: "tauri://drag-drop",
        payload: { paths: [path], position: { x: 1, y: 1 } },
      }),
    sound,
  );
  await page.getByTestId("people").selectOption(people === "auto" ? "" : people);
  await page.getByTestId("start-import").click();
  const row = page.locator(".meetings li", { hasText: basename(sound, extname(sound)) });
  await row.getByRole("progressbar").waitFor();
  await shot("processing");
  step("the import runs");
  await until("the meeting is ready or failed", async () => /已整理|沒有完成|失敗/.test(await row.textContent()), 900_000);
  await shot("processed");
  const said = await row.textContent();
  assert.match(said, /已整理/, said);
  step("the meeting is ready");

  await row.getByRole("link").click();
  await page.locator("[data-line='0']").waitFor();
  const lines = await page.locator("[data-line]").count();
  await shot("transcript");
  const voices = new Set(await page.locator("[data-line] .who").allTextContents());
  step(`${lines} lines of ${voices.size} people`);
  await page.getByRole("tab", { name: "會議紀錄" }).click();
  await shot("minutes");
  await page.getByRole("tab", { name: "逐字稿" }).click();

  const last = page.locator(`[data-line='${lines - 1}']`);
  await last.locator("button").first().click();
  await until("the sound to jump to the line and play", async () => (await seconds()) > 0 && !(await page.locator("audio").evaluateAll((all) => all.some((a) => a.error))));
  step(`the last line plays from ${await seconds()} s`);
  await shot("playing");

  const [meeting] = readdirSync(join(data, "meetings"));
  const saved = () => JSON.parse(readFileSync(join(data, "meetings", meeting, "transcript.json"), "utf8")).utterances;
  const whole = saved();
  // A 「嗯，」 cannot be cut.
  const at = whole.findIndex((u) => u.text.length >= 6);
  await page.locator(`[data-line='${at}'] .said`).dblclick();
  await page.keyboard.press("Home");
  for (let i = 0; i < whole[at].text.length >> 1; i++) await page.keyboard.press("ArrowRight");
  await page.getByRole("button", { name: /從這裡切成兩句/ }).click();
  await until("the cut to be saved", () => saved().length === whole.length + 1);
  await shot("cut");
  await page.locator(`[data-line='${at}'] .said`).dblclick();
  await page.getByRole("button", { name: /^和下一句合併：/ }).click();
  await until("the joined line to be saved", () => saved().length === whole.length);
  assert.ok(JSON.stringify(saved()) === JSON.stringify(whole.map((u, i) => (i === at ? { ...u, origin: "user" } : u))), "the joined line is not what was cut");
  step("a line was cut in two and joined again, with the same words and times");

  await page.getByTestId("back").click();
  await page.getByTestId("new-recording").click();
  await page.getByTestId("start-recording").click();
  await page.getByTestId("rec-clock").waitFor();
  const recording = await until("mic.pcm to grow", () => {
    const found = ps(`(Get-ChildItem -Recurse -Filter mic.pcm '${data}').FullName`);
    return found && statSync(found).size > 32_000 && found;
  });
  const finals = page.locator(".caption:not(.draft)");
  await until("three finished captions", async () => (await finals.count()) >= 3, 180_000);
  await shot("recording");
  step(`${await finals.count()} finished captions`);
  await page.reload();
  await page.getByTestId("rec-clock").waitFor();
  await until("the captions to come back", async () => (await finals.count()) >= 3);
  step("the recording and its captions go on after a reload of the page");
  const before = statSync(recording).size;
  await until("the recording to go on", () => statSync(recording).size > before);
  await page.getByTestId("stop-recording").click();
  await until("the recording to stop", () => JSON.parse(readFileSync(join(recording, "..", "recording.json"), "utf8")).state === "stopped");
  await sleep(1500);
  await shot("stopped");
  step(`the recording stopped; the page shows ${await page.evaluate(() => location.hash)}`);

  const heard = join(recording, "..", "transcript.json");
  await until("the recording to be written out", () => existsSync(heard), 300_000);
  await page.locator("[data-line='0']").waitFor({ timeout: 60_000 });
  await shot("recording-transcript");
  // The recorder puts the same sound on both tracks, as a microphone does that hears only the loudspeakers.
  const written = JSON.parse(readFileSync(heard, "utf8")).utterances;
  const mine = written.filter((u) => u.track === "mic");
  step(`the recording has ${written.length - mine.length} lines of the computer and ${mine.length} of the microphone`);
  assert.ok(written.length > mine.length, "nothing the computer played was written");
  const repeated = mine.filter((u) => u.start_ms > 5000).map((u) => u.start_ms);
  assert.deepEqual(repeated, [], "what the computer played was written again as the user's words, at these ms");

  console.log(errors.length ? `errors in the page:\n${errors.join("\n")}` : "no errors in the page");
}

let failed = false;
try {
  await drive();
} catch (error) {
  failed = true;
  console.log(error.stack);
  if (page) await shot("failed").catch(() => {});
}
const { found } = family(child.pid);
ps(`(Get-Process -Id ${child.pid}).CloseMainWindow()`);
await until("the window to close", () => child.exitCode !== null).catch(() => {
  failed = true;
  console.log("the window did not close");
  child.kill();
});
await sleep(1000);
const left = family(child.pid).stillThere(found);
console.log(`left running: ${left.map((p) => p.Name).join(", ") || "nothing"}`);
process.exit(failed || left.length ? 1 : 0);
