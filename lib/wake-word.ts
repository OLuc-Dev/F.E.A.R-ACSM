// Wake word ("Fear"): an opt-in gate over the always-listening microphone.
// Off by default — F.E.A.R. keeps answering everything it hears. On, a
// transcript only counts when it starts with the name (or follows within the
// conversation window), so music, videos and other people in the room don't
// turn into commands. Detection runs on the transcript already produced by
// the existing pipeline: no new model, no extra service, nothing leaves the PC.

const WAKE_KEY = "fear.voice.wake";

/** How long after waking (or after each accepted sentence) plain speech counts. */
export const WAKE_WINDOW_MS = 45_000;

/** Whether the wake-word gate is on (no, unless turned on). */
export function loadWakeWord(): boolean {
  try {
    return window.localStorage.getItem(WAKE_KEY) === "on";
  } catch {
    return false;
  }
}

export function saveWakeWord(on: boolean): void {
  try {
    window.localStorage.setItem(WAKE_KEY, on ? "on" : "off");
  } catch {
    // Storage unavailable: the choice lasts for this session.
  }
}

// The name as speech-to-text tends to write it in pt-BR, plus the spelled-out
// form. A leading "ei/ô/hey" is fine and gets dropped with the name.
const WAKE_PATTERN =
  /^\s*(?:ei|ô|hey|hei)?[\s,!.]*(?:fear|fier|f\.?\s?e\.?\s?a\.?\s?r\.?|fearzinho)\b[\s,!.]*/iu;

export interface WakeParse {
  /** The sentence called F.E.A.R. by name. */
  woke: boolean;
  /** What remains after the name ("" when only the name was said). */
  command: string;
}

/** Split a transcript into wake word + command, if it starts with the name. */
export function parseWake(text: string): WakeParse {
  const match = WAKE_PATTERN.exec(text);
  if (!match) return { woke: false, command: text.trim() };
  return { woke: true, command: text.slice(match[0].length).trim() };
}

/**
 * Stateful gate: `accept` returns the command to run, "" when only the name
 * was said (awake now, waiting), or null when the sentence is not for
 * F.E.A.R. and should be ignored in silence.
 */
export function createWakeGate(windowMs: number = WAKE_WINDOW_MS) {
  let awakeUntil = 0;
  return {
    accept(text: string, now: number = Date.now()): string | null {
      const { woke, command } = parseWake(text);
      if (woke) {
        awakeUntil = now + windowMs;
        return command;
      }
      if (now < awakeUntil) {
        awakeUntil = now + windowMs;
        return command;
      }
      return null;
    },
    /** Close the window (the setting was turned off, or "silêncio"). */
    reset() {
      awakeUntil = 0;
    },
    isAwake(now: number = Date.now()): boolean {
      return now < awakeUntil;
    },
  };
}

export type WakeGate = ReturnType<typeof createWakeGate>;
