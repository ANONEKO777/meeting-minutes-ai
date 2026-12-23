// Opens the built page in a headless browser, against its own mock server.
import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { chromium, webkit } from "playwright-core";
import { preview } from "vite";
import { createMock } from "../dev/mock.mjs";

const root = fileURLToPath(new URL("..", import.meta.url));

/** `edge` is close to WebView2. `webkit` is Playwright's build, a stand-in for WKWebView and WebKitGTK and neither of them. */
export const BROWSERS = {
  edge: () => chromium.launch({ channel: "msedge", args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] }),
  webkit: () => webkit.launch(),
};

/**
 * Whether the browser has to be given a sound that plays by the clock. Playwright's WebKit plays through Media
 * Foundation on Windows, and while the Windows session has no sound output, as after a remote desktop disconnects,
 * it loads no file at all and reports no error. No web view that the app ships with works that way.
 */
export async function needsClockSound(name, browser, mock) {
  if (name !== "webkit" || process.platform !== "win32") return false;
  const p = await browser.newPage();
  const loads = await p.evaluate(
    (url) =>
      new Promise((resolve) => {
        const audio = new Audio(url);
        audio.addEventListener("loadedmetadata", () => resolve(true));
        setTimeout(() => resolve(false), 5000);
      }),
    `http://127.0.0.1:${mock.port}/api/meetings/m-week/audio?token=dev`,
  );
  await p.close();
  return !loads;
}

/** Runs in the page. It reads the header of the real file, and seeks and tells the time the way the HTML standard says. */
function playByTheClock() {
  const SEEK_MS = 40;
  const TELL_MS = 250;
  window.Audio = class extends EventTarget {
    preload = "";
    readyState = 0;
    duration = NaN;
    paused = true;
    #src = "";
    #rate = 1;
    #at = 0;
    #since = null;
    #seek;
    #load = new AbortController();

    constructor() {
      super();
      setInterval(() => this.#since !== null && this.#tell("timeupdate"), TELL_MS);
    }
    #tell(event) {
      if (this.ended && !this.paused) {
        this.#hold();
        this.paused = true;
        for (const last of ["timeupdate", "pause", "ended"]) this.dispatchEvent(new Event(last));
      } else this.dispatchEvent(new Event(event));
    }
    #hold() {
      this.#at = this.currentTime;
      this.#since = null;
    }
    #run() {
      if (this.paused || this.readyState < 3) return;
      this.#since = performance.now();
      this.#tell("playing");
    }
    get ended() {
      return this.currentTime >= this.duration;
    }
    get currentTime() {
      const played = this.#since === null ? 0 : ((performance.now() - this.#since) / 1000) * this.#rate;
      return Math.min(this.#at + played, this.duration || 0);
    }
    set currentTime(to) {
      this.#at = Math.min(Math.max(0, to), this.duration);
      this.#since = null;
      this.readyState = 1;
      clearTimeout(this.#seek);
      this.#tell("seeking");
      this.#seek = setTimeout(() => {
        this.readyState = 4;
        this.#tell("timeupdate");
        this.#tell("seeked");
        this.#run();
      }, SEEK_MS);
    }
    get playbackRate() {
      return this.#rate;
    }
    set playbackRate(rate) {
      const running = this.#since !== null;
      this.#hold();
      this.#rate = rate;
      if (running) this.#since = performance.now();
    }
    set src(url) {
      this.#src = url;
    }
    removeAttribute() {
      this.#src = "";
    }
    async load() {
      this.#load.abort();
      this.#load = new AbortController();
      const { signal } = this.#load;
      clearTimeout(this.#seek);
      Object.assign(this, { readyState: 0, duration: NaN, paused: true });
      this.#at = 0;
      this.#since = null;
      if (this.#src === "") return;
      try {
        const res = await fetch(this.#src, { signal });
        const { value } = await res.body.getReader().read();
        this.#load.abort();
        const header = new DataView(value.buffer, value.byteOffset);
        if (!res.ok || header.getUint32(0) !== 0x52494646) throw new Error("not a sound");
        this.duration = header.getUint32(40, true) / header.getUint32(28, true);
        this.readyState = 4;
        this.#tell("loadedmetadata");
        this.#run();
      } catch {
        if (!signal.aborted) this.#tell("error");
      }
    }
    async play() {
      if (!this.paused) return;
      if (this.ended) this.currentTime = 0;
      this.paused = false;
      this.#tell("play");
      this.#run();
    }
    pause() {
      if (this.paused) return;
      this.#hold();
      this.paused = true;
      this.#tell("pause");
    }
  };
}

/** Serves `dist-mock`, which `npm run e2e` builds with the stand-in for the shell. */
export async function servePage() {
  const server = await preview({ root, logLevel: "error", build: { outDir: "dist-mock" }, preview: { port: 0, host: "127.0.0.1" } });
  return { url: `http://127.0.0.1:${server.httpServer.address().port}/`, close: () => server.close() };
}

export async function startMock() {
  const server = createMock();
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const post = (path, body = {}) => fetch(`http://127.0.0.1:${port}/dev/${path}`, { method: "POST", body: JSON.stringify(body) });
  return {
    port,
    control: (knobs) => post("control", knobs),
    reset: () => post("reset"),
    captureFails: () => post("capture-failed"),
    captureNotice: (notice) => post("capture-notice", notice),
    saved: async () => (await fetch(`http://127.0.0.1:${port}/dev/saved`)).json(),
    terms: async () => (await fetch(`http://127.0.0.1:${port}/dev/terms`)).json(),
    record: async (id) => (await (await fetch(`http://127.0.0.1:${port}/dev/meetings`)).json())[id],
    close: () => {
      server.closeAllConnections();
      server.close();
    },
  };
}

export async function openPage(browser, page, mock, { clockSound = false, ...options } = {}) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 860 }, locale: "zh-TW", ...options });
  if (clockSound) await context.addInitScript(playByTheClock);
  const p = await context.newPage();
  const outside = [];
  const errors = [];
  p.on("request", (r) => !/^(http:\/\/127\.0\.0\.1:|data:|blob:)/.test(r.url()) && outside.push(r.url()));
  p.on("pageerror", (e) => errors.push(String(e)));
  p.setDefaultTimeout(8000);
  const at = (hash) => `${page.url}?mock=${mock.port}#/${hash}`;
  await p.goto(at(""));
  return {
    p,
    outside,
    errors,
    /** A new load, so no state is left from the lane before. */
    open: async (hash) => {
      await p.goto("about:blank");
      await p.goto(at(hash));
    },
    id: (name) => p.getByTestId(name),
    button: (name) => p.getByRole("button", { name, exact: true }),
    close: () => context.close(),
  };
}

export const folder = (path) => {
  mkdirSync(path, { recursive: true });
  return path;
};
