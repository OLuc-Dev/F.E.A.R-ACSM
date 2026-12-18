import { describe, expect, it } from "vitest";

import {
  clickSampleWorthLearning,
  ConfusionDetector,
  EyeContact,
  fuseGaze,
  type GazePoint,
  InterestTracker,
  InterruptionBudget,
} from "@/lib/gaze";

const point = (x: number, y: number, t: number, source: GazePoint["source"] = "mouse"): GazePoint => ({
  x,
  y,
  t,
  source,
});

describe("fuseGaze", () => {
  it("uses whichever signal exists", () => {
    expect(fuseGaze(null, { x: 10, y: 20, movedAt: 0 }, 100)?.source).toBe("mouse");
    expect(fuseGaze({ x: 10, y: 20 }, null, 100)?.source).toBe("eye");
    expect(fuseGaze(null, null, 100)).toBeNull();
  });

  it("trusts a just-moved mouse more, a still mouse less", () => {
    const eye = { x: 0, y: 0 };
    const mouse = { x: 1000, y: 0, movedAt: 0 };
    const fresh = fuseGaze(eye, mouse, 0)!;
    const stale = fuseGaze(eye, mouse, 10_000)!;
    expect(fresh.x).toBeGreaterThan(600);
    expect(stale.x).toBeLessThan(400);
    expect(fresh.source).toBe("fusion");
  });

  it("trusts a poorly calibrated eye less", () => {
    const eye = { x: 0, y: 0 };
    const mouse = { x: 1000, y: 0, movedAt: 0 };
    const good = fuseGaze(eye, mouse, 5000, 60)!;
    const poor = fuseGaze(eye, mouse, 5000, 400)!;
    expect(poor.x).toBeGreaterThan(good.x);
  });
});

describe("InterestTracker", () => {
  it("needs dwell plus corroboration, not a passing glance", () => {
    const tracker = new InterestTracker();
    expect(tracker.update(point(100, 100, 0), null)).toBeNull();
    expect(tracker.update(point(100, 100, 1000), null)).toBeNull(); // too brief
    // Dwell alone, typing recently, no mouse: not enough.
    tracker.noteTyping(1500);
    expect(tracker.update(point(100, 100, 2000), null)).toBeNull();
    // Mouse near the gaze corroborates.
    const event = tracker.update(point(100, 100, 4200), { x: 150, y: 120 });
    expect(event?.region).toBe("0:0");
    expect(event!.score).toBeGreaterThanOrEqual(1.6);
  });

  it("fires once per dwell and re-arms after leaving", () => {
    const tracker = new InterestTracker();
    tracker.update(point(100, 100, 0), { x: 100, y: 100 });
    expect(tracker.update(point(100, 100, 2000), { x: 100, y: 100 })).not.toBeNull();
    expect(tracker.update(point(100, 100, 4000), { x: 100, y: 100 })).toBeNull();
    tracker.update(point(900, 100, 4500), { x: 900, y: 100 }); // look away
    tracker.update(point(100, 100, 5000), { x: 100, y: 100 }); // come back
    const again = tracker.update(point(100, 100, 7000), { x: 100, y: 100 });
    expect(again?.revisits).toBeGreaterThanOrEqual(1);
  });
});

describe("InterruptionBudget", () => {
  it("enforces hold, cooldown, and the hourly cap", () => {
    const budget = new InterruptionBudget(90_000, 2);
    expect(budget.mayInterrupt(0, true)).toBe(false); // someone is talking
    expect(budget.mayInterrupt(0, false)).toBe(true);
    budget.spend(0);
    expect(budget.mayInterrupt(30_000, false)).toBe(false); // cooldown
    expect(budget.mayInterrupt(90_000, false)).toBe(true);
    budget.spend(90_000);
    expect(budget.mayInterrupt(180_000, false)).toBe(false); // hourly cap
    expect(budget.mayInterrupt(3_700_000, false)).toBe(true); // hour passed
  });
});

describe("ConfusionDetector", () => {
  it("notices bouncing between two regions", () => {
    const detector = new ConfusionDetector();
    expect(detector.update(point(100, 100, 0))).toBe(false);
    expect(detector.update(point(900, 100, 2000))).toBe(false);
    expect(detector.update(point(100, 100, 4000))).toBe(false);
    expect(detector.update(point(900, 100, 6000))).toBe(true);
    // Not again right away for the same episode.
    expect(detector.update(point(100, 100, 8000))).toBe(false);
  });

  it("notices being stuck on a revisited region", () => {
    const detector = new ConfusionDetector();
    detector.update(point(100, 100, 0));
    detector.update(point(900, 100, 1000));
    detector.update(point(100, 100, 2000)); // back again
    expect(detector.update(point(100, 100, 10_000))).toBe(false);
    expect(detector.update(point(100, 100, 15_000))).toBe(true);
  });

  it("stays quiet during ordinary reading", () => {
    const detector = new ConfusionDetector();
    for (let i = 0; i < 10; i++) {
      expect(detector.update(point(100 + i * 260, 100, i * 3000))).toBe(false);
    }
  });
});

describe("EyeContact", () => {
  const rect = { left: 400, top: 200, right: 700, bottom: 600 };

  it("wakes after about a second of looking at F.E.A.R., once per look", () => {
    const contact = new EyeContact();
    expect(contact.update(point(550, 400, 0, "eye"), rect)).toBe(false);
    expect(contact.update(point(550, 400, 900, "eye"), rect)).toBe(false);
    expect(contact.update(point(550, 400, 1100, "eye"), rect)).toBe(true);
    expect(contact.update(point(550, 400, 2000, "eye"), rect)).toBe(false);
    contact.update(point(100, 100, 2500, "eye"), rect); // look away: re-arm
    expect(contact.update(point(550, 400, 3000, "eye"), rect)).toBe(false);
    expect(contact.update(point(550, 400, 4200, "eye"), rect)).toBe(true);
  });
});

describe("clickSampleWorthLearning", () => {
  it("learns only from clicks near the estimate", () => {
    expect(clickSampleWorthLearning({ x: 100, y: 100 }, { x: 180, y: 120 }, 100)).toBe(true);
    expect(clickSampleWorthLearning({ x: 100, y: 100 }, { x: 900, y: 700 }, 100)).toBe(false);
    expect(clickSampleWorthLearning(null, { x: 0, y: 0 }, 100)).toBe(false);
  });
});
