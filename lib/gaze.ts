// Where the person is looking, and whether it's worth saying something.
//
// Two signals feed this: the mouse (always available, no camera) and the
// calibrated eye estimate from the webcam (lib/visual-attention.ts). Neither
// is treated as a command — looking is context. An "interest" event needs
// dwell plus corroboration (the mouse near the gaze, a revisit, typing
// paused), and every proactive remark spends from an interruption budget:
// a cooldown, an hourly cap, and never while either side is talking.
// Everything here is pure and clock-injected, so it's testable without a
// webcam, a mouse, or a room.

export interface GazePoint {
  x: number;
  y: number;
  t: number;
  source: "mouse" | "eye" | "fusion";
}

export type ProactiveMode = "silencioso" | "sussurro" | "fala";
export const PROACTIVE_MODES: ProactiveMode[] = ["silencioso", "sussurro", "fala"];
export const PROACTIVE_LABEL: Record<ProactiveMode, string> = {
  silencioso: "silencioso",
  sussurro: "sussurro",
  fala: "falando",
};

const PROACTIVE_KEY = "fear.gaze.proactive";

export function loadProactiveMode(): ProactiveMode {
  try {
    const saved = window.localStorage.getItem(PROACTIVE_KEY);
    return saved === "silencioso" || saved === "fala" ? saved : "sussurro";
  } catch {
    return "sussurro";
  }
}

export function saveProactiveMode(mode: ProactiveMode): void {
  try {
    window.localStorage.setItem(PROACTIVE_KEY, mode);
  } catch {
    // Storage unavailable: the choice lasts for this session.
  }
}

export function nextProactiveMode(mode: ProactiveMode): ProactiveMode {
  const index = PROACTIVE_MODES.indexOf(mode);
  return PROACTIVE_MODES[(index + 1) % PROACTIVE_MODES.length];
}

// --- regions -------------------------------------------------------------------

/** Coarse grid cell for a point: webcam gaze is region-accurate, not pixel. */
export function regionOf(point: { x: number; y: number }, cell = 240): string {
  return `${Math.floor(point.x / cell)}:${Math.floor(point.y / cell)}`;
}

function distance(a: { x: number; y: number }, b: { x: number; y: number }): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

// --- fusion --------------------------------------------------------------------

/**
 * Fuse the eye estimate with the mouse. A mouse that moved recently is the
 * stronger signal (people park it where they read); a still mouse fades and
 * the eye takes over. Calibration error widens the eye's uncertainty.
 */
export function fuseGaze(
  eye: { x: number; y: number } | null,
  mouse: { x: number; y: number; movedAt: number } | null,
  now: number,
  calibrationErrorPx = 120,
): GazePoint | null {
  if (!eye && !mouse) return null;
  if (!eye && mouse) return { x: mouse.x, y: mouse.y, t: now, source: "mouse" };
  if (eye && !mouse) return { x: eye.x, y: eye.y, t: now, source: "eye" };
  if (!eye || !mouse) return null;
  const mouseAge = Math.max(0, now - mouse.movedAt);
  // Mouse weight: 0.75 just after moving, decaying to 0.2 after ~4s still.
  const mouseWeight = 0.2 + 0.55 * Math.exp(-mouseAge / 1500);
  // A poor calibration trusts the eye less.
  const eyeTrust = Math.max(0.3, Math.min(1, 120 / Math.max(40, calibrationErrorPx)));
  const eyeWeight = (1 - mouseWeight) * eyeTrust;
  const total = mouseWeight + eyeWeight;
  return {
    x: (mouse.x * mouseWeight + eye.x * eyeWeight) / total,
    y: (mouse.y * mouseWeight + eye.y * eyeWeight) / total,
    t: now,
    source: "fusion",
  };
}

// --- interest ------------------------------------------------------------------

export const INTEREST_TUNING = {
  /** Looking at one region this long is the first sign of interest. */
  dwellMs: 1800,
  /** Mouse within this of the gaze corroborates it. */
  mouseNearPx: 220,
  /** Typing within this window means hands busy: don't interrupt. */
  typingPauseMs: 2500,
  /** Score needed to call it interest (dwell alone is 1). */
  threshold: 1.6,
} as const;

export interface InterestEvent {
  point: GazePoint;
  region: string;
  score: number;
  dwellMs: number;
  revisits: number;
}

/**
 * Watches a gaze stream for sustained interest in one region. Emits at most
 * once per dwell: after firing, the gaze must leave the region (or the
 * cooldown pass) before the same region can interest again.
 */
export class InterestTracker {
  private region: string | null = null;
  private since = 0;
  private firedFor: string | null = null;
  private visits = new Map<string, number>();
  private lastTypedAt = -Infinity;

  noteTyping(t: number): void {
    this.lastTypedAt = t;
  }

  reset(): void {
    this.region = null;
    this.firedFor = null;
    this.visits.clear();
    this.lastTypedAt = -Infinity;
  }

  update(point: GazePoint, mouse: { x: number; y: number } | null): InterestEvent | null {
    const region = regionOf(point);
    if (region !== this.region) {
      if (this.region !== null && this.firedFor === this.region) this.firedFor = null;
      this.region = region;
      this.since = point.t;
      this.visits.set(region, (this.visits.get(region) ?? 0) + 1);
      return null;
    }
    const dwellMs = point.t - this.since;
    if (dwellMs < INTEREST_TUNING.dwellMs || this.firedFor === region) return null;

    let score = 1; // the dwell itself
    if (mouse && distance(mouse, point) <= INTEREST_TUNING.mouseNearPx) score += 0.5;
    const revisits = (this.visits.get(region) ?? 1) - 1;
    if (revisits >= 1) score += 0.4;
    if (point.t - this.lastTypedAt >= INTEREST_TUNING.typingPauseMs) score += 0.3;
    if (point.source === "fusion") score += 0.2; // eye and mouse agree-ish
    if (score < INTEREST_TUNING.threshold) return null;

    this.firedFor = region;
    return { point, region, score, dwellMs, revisits };
  }
}

// --- interruption budget ---------------------------------------------------------

export const BUDGET_TUNING = {
  cooldownMs: 90_000,
  maxPerHour: 6,
} as const;

/**
 * Whether F.E.A.R. may speak first right now. Silence is the default state;
 * a remark must be earned by interest and paid for from this budget.
 */
export class InterruptionBudget {
  private spentAt: number[] = [];
  private lastAt = -Infinity;

  constructor(
    private cooldownMs: number = BUDGET_TUNING.cooldownMs,
    private maxPerHour: number = BUDGET_TUNING.maxPerHour,
  ) {}

  mayInterrupt(now: number, hold: boolean): boolean {
    if (hold) return false;
    if (now - this.lastAt < this.cooldownMs) return false;
    this.spentAt = this.spentAt.filter((t) => now - t < 3_600_000);
    return this.spentAt.length < this.maxPerHour;
  }

  spend(now: number): void {
    this.lastAt = now;
    this.spentAt.push(now);
  }

  reset(): void {
    this.spentAt = [];
    this.lastAt = -Infinity;
  }
}

// --- confusion -------------------------------------------------------------------

export const CONFUSION_TUNING = {
  /** A-B-A-B within this window reads as going back and forth. */
  windowMs: 20_000,
  /** Or one region held this long with revisits: stuck on something. */
  stuckMs: 12_000,
} as const;

/**
 * Detects the shape of being stuck: bouncing between two regions, or holding
 * one region far longer than reading takes after returning to it. The offer
 * of help still goes through the interruption budget — this only notices.
 */
export class ConfusionDetector {
  private trail: { region: string; t: number }[] = [];
  private regionSince = 0;
  private current: string | null = null;
  private visits = new Map<string, number>();
  private firedAt = -Infinity;

  reset(): void {
    this.trail = [];
    this.current = null;
    this.visits.clear();
    this.firedAt = -Infinity;
  }

  /** True once per stuck episode (the budget decides whether to speak). */
  update(point: GazePoint): boolean {
    const region = regionOf(point);
    if (region !== this.current) {
      this.current = region;
      this.regionSince = point.t;
      this.visits.set(region, (this.visits.get(region) ?? 0) + 1);
      this.trail.push({ region, t: point.t });
      this.trail = this.trail.filter((entry) => point.t - entry.t <= CONFUSION_TUNING.windowMs);
      const regions = this.trail.map((entry) => entry.region);
      const bouncing =
        regions.length >= 4 &&
        regions[regions.length - 1] === regions[regions.length - 3] &&
        regions[regions.length - 2] === regions[regions.length - 4] &&
        regions[regions.length - 1] !== regions[regions.length - 2];
      if (bouncing && point.t - this.firedAt > CONFUSION_TUNING.windowMs) {
        this.firedAt = point.t;
        return true;
      }
      return false;
    }
    const stuck =
      point.t - this.regionSince >= CONFUSION_TUNING.stuckMs && (this.visits.get(region) ?? 0) >= 2;
    if (stuck && point.t - this.firedAt > CONFUSION_TUNING.windowMs) {
      this.firedAt = point.t;
      return true;
    }
    return false;
  }
}

// --- eye contact -------------------------------------------------------------------

export const EYE_CONTACT_MS = 1000;

/**
 * Looking at F.E.A.R. itself for about a second wakes it, the way eye
 * contact starts a conversation. Fires once per look; looking away re-arms.
 */
export class EyeContact {
  private since: number | null = null;
  private fired = false;

  reset(): void {
    this.since = null;
    this.fired = false;
  }

  update(
    point: GazePoint | null,
    rect: { left: number; top: number; right: number; bottom: number } | null,
  ): boolean {
    const inside =
      point !== null &&
      rect !== null &&
      point.x >= rect.left &&
      point.x <= rect.right &&
      point.y >= rect.top &&
      point.y <= rect.bottom;
    if (!inside || !point) {
      this.since = null;
      this.fired = false;
      return false;
    }
    if (this.since === null) this.since = point.t;
    if (!this.fired && point.t - this.since >= EYE_CONTACT_MS) {
      this.fired = true;
      return true;
    }
    return false;
  }
}

// --- click recalibration -------------------------------------------------------------

/**
 * A click is a labelled gaze sample — people look at what they click — but
 * only when the current estimate is already near the click. Teaching from a
 * far-off click would train the model on a look that never happened.
 */
export function clickSampleWorthLearning(
  predicted: { x: number; y: number } | null,
  click: { x: number; y: number },
  calibrationErrorPx: number,
): boolean {
  if (!predicted) return false;
  return distance(predicted, click) <= Math.max(160, calibrationErrorPx * 2);
}
