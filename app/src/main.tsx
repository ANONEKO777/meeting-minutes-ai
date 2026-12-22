import { createRoot } from "react-dom/client";
import "./styles/base.css";
import "./styles/screens.css";
import { App } from "./App";

// The mock build never runs in the shell. It does not look for one, because WebKit may keep the window of the page before.
if (import.meta.env.MODE === "mock" || (import.meta.env.DEV && !("__TAURI_INTERNALS__" in window))) {
  const { installStandIn } = await import("../dev/standin");
  installStandIn();
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
