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
    record: async (id) => (await (await fetch(`http://127.0.0.1:${port}/dev/meetings`)).json())[id],
    close: () => {
      server.closeAllConnections();
      server.close();
    },
  };
}

export async function openPage(browser, page, mock, options = {}) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 860 }, locale: "zh-TW", ...options });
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
