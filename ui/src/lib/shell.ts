// SPDX-License-Identifier: AGPL-3.0-or-later
// Bridges to the desktop shell when the UI runs inside it; browser fallbacks otherwise.

declare global {
  interface Window {
    __TAURI__?: {
      core: { invoke: <T>(cmd: string, args?: Record<string, unknown>) => Promise<T> };
    };
  }
}

export const inShell = () => typeof window !== "undefined" && !!window.__TAURI__;

// The Linux app's engine (WebKitGTK 2.54) starts a microphone recording but gets no
// sound from a real device, through PipeWire or PulseAudio alike; Firefox and Chrome
// on the same computer record. Inside the Linux app, people choose a file instead.
export const shellCanRecord = () => !(inShell() && /Linux/.test(navigator.userAgent));

// Nor does it hand a dropped file to the page: from a file manager a drop arrives
// with no files and an empty uri-list (Plasma on Wayland, 2026-11-28). So inside the
// Linux app, files are chosen, never dropped.
export const shellTakesDrops = shellCanRecord;

// A file dropped anywhere but a drop zone would open in the window itself, and the
// app has no Back button to return from it. Drop zones handle their own drops first.
export function guardFileDrops() {
  const files = (e: DragEvent) => !!e.dataTransfer?.types?.includes("Files");
  window.addEventListener("dragover", (e) => {
    if (!files(e) || e.defaultPrevented) return;
    e.preventDefault();
    e.dataTransfer!.dropEffect = "none";
  });
  window.addEventListener("drop", (e) => {
    if (files(e)) e.preventDefault();
  });
}

// The folder the person chose, or null if they closed the picker. Throws if the
// picker could not be opened at all, so the caller can say so instead of doing nothing.
export async function pickFolder(): Promise<string | null> {
  if (!inShell()) return null;
  return await window.__TAURI__!.core.invoke<string | null>("pick_folder");
}

export function openExternal(url: string) {
  if (inShell()) {
    window.__TAURI__!.core.invoke("open_external", { url }).catch(() => window.open(url, "_blank"));
  } else {
    window.open(url, "_blank", "noopener");
  }
}

// "http://127.0.0.1:7788.evil.example/" starts with "http://127.0.0.1:7788": compare parsed origins.
function sameOrigin(href: string): boolean {
  try {
    return new URL(href, location.href).origin === location.origin;
  } catch {
    return false;
  }
}

// Links that leave the app open in the system browser, never inside the app window.
export function routeExternalLinks() {
  document.addEventListener("click", (e) => {
    const a = (e.target as HTMLElement).closest?.("a[href]") as HTMLAnchorElement | null;
    if (!a) return;
    const href = a.getAttribute("href") ?? "";
    if (/^https?:\/\//.test(href) && !sameOrigin(href)) {
      e.preventDefault();
      openExternal(href);
    }
  });
}
