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
  window.setTimeout(() => {
    bootSplash.classList.add("boot-splash--leaving");
    window.setTimeout(() => bootSplash.remove(), 420);
  }, 1650);
}
