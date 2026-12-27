/**
 * Retro terminal theme (Lucas's video 1, idea #2): green-on-black, mono
 * type and CRT scanlines, toggled by the `terminal` class on <html> and
 * remembered across visits. Independent of the light/dark choice — turning
 * it off returns to whichever theme was active before.
 */

const KEY = "fear-terminal-theme";
export const TERMINAL_CLASS = "terminal";

export function loadTerminalTheme(): boolean {
  try {
    return window.localStorage.getItem(KEY) === "on";
  } catch {
    return false;
  }
}

export function applyTerminalTheme(on: boolean): void {
  document.documentElement.classList.toggle(TERMINAL_CLASS, on);
  try {
    window.localStorage.setItem(KEY, on ? "on" : "off");
  } catch {
    // Private mode etc. — the class still applies for this session.
  }
}
