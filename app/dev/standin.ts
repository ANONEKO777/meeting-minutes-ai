/**
 * The desktop shell's part, for a page in a normal browser. Every command goes to `dev/mock.mjs`, so the app
 * itself runs the same code as in the shell. `?mock=<port>` picks another mock than the default one.
 */
import { emit } from "@tauri-apps/api/event";
import { mockIPC, mockWindows } from "@tauri-apps/api/mocks";

export function installStandIn(): void {
  const port = new URLSearchParams(window.location.search).get("mock") ?? "8799";
  const base = `http://127.0.0.1:${port}/dev`;
  mockWindows("main");
  mockIPC(
    async (command, args) => {
      const plain = JSON.stringify(args, (_, v: unknown) => (v instanceof Uint8Array ? [...v] : v));
      const res = await fetch(`${base}/invoke/${command}`, { method: "POST", body: plain });
      const answer = (await res.json()) as { value?: unknown; error?: unknown };
      if (answer.error !== undefined) throw answer.error;
      return answer.value;
    },
    { shouldMockEvents: true },
  );
  const events = new EventSource(`${base}/events`);
  for (const name of ["capture_levels", "capture_notice", "capture_failed"]) events.addEventListener(name, (e: MessageEvent<string>) => void emit(name, JSON.parse(e.data)));

  // A browser hides where a dropped file is, so the name stands for the path.
  const drag = (type: "tauri://drag-over" | "tauri://drag-leave" | "tauri://drag-drop") => (e: DragEvent) => {
    e.preventDefault();
    const paths = [...(e.dataTransfer?.files ?? [])].map((f) => f.name);
    void emit(type, { paths, position: { x: e.clientX, y: e.clientY } });
  };
  window.addEventListener("dragover", drag("tauri://drag-over"));
  window.addEventListener("dragleave", drag("tauri://drag-leave"));
  window.addEventListener("drop", drag("tauri://drag-drop"));
}
