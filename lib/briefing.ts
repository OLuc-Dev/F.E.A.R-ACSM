// The startup briefing: when F.E.A.R. opens it greets you with the day in a
// few spoken sentences (the backend composes the text). Not on every open —
// at most once per gap below, or when the local day turns over — so reopening
// the window to check something doesn't earn the whole speech again.

const STORAGE_KEY = "fear.briefing";

/** Minimum time between two automatic briefings on the same local day. */
export const BRIEFING_GAP_MS = 4 * 60 * 60_000;

export interface LastBriefing {
  /** When the last automatic briefing was spoken (epoch ms). */
  at: number;
  /** App version at that moment, to spot "what changed since last time". */
  version: string;
}

/** Whether the automatic briefing is due: never given, a new day, or gap met. */
export function shouldBrief(lastAt: number | null, now: Date): boolean {
  if (lastAt === null) return true;
  const last = new Date(lastAt);
  const sameDay =
    last.getFullYear() === now.getFullYear() &&
    last.getMonth() === now.getMonth() &&
    last.getDate() === now.getDate();
  if (!sameDay) return true;
  return now.getTime() - lastAt >= BRIEFING_GAP_MS;
}

/** The last automatic briefing, or null (never, or storage unavailable). */
export function loadLastBriefing(): LastBriefing | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<LastBriefing>;
    if (typeof parsed.at !== "number" || typeof parsed.version !== "string") return null;
    return { at: parsed.at, version: parsed.version };
  } catch {
    return null;
  }
}

export function saveLastBriefing(at: number, version: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ at, version }));
  } catch {
    // Storage unavailable: the briefing may repeat next open, nothing worse.
  }
}

/**
 * The one "what changed since last session" the panel can actually detect:
 * the app itself updated. Anything else would be guessing.
 */
export function withVersionNote(text: string, currentVersion: string, previousVersion: string): string {
  if (!text || !currentVersion || !previousVersion) return text;
  if (currentVersion === previousVersion) return text;
  return `${text} Atualizei pra versão ${currentVersion} desde a última vez.`;
}
