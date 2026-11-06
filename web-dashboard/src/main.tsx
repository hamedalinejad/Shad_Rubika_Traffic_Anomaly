import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.tsx";

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Dashboard root element was not found.");
}

createRoot(rootElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

const bootSplash = document.getElementById("boot-splash");
if (bootSplash) {
  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  const displayDurationMs = reducedMotion ? 650 : 4950;
  window.setTimeout(() => {
    bootSplash.classList.add("boot-splash--leaving");
    window.setTimeout(() => bootSplash.remove(), 420);
  }, displayDurationMs);
}
