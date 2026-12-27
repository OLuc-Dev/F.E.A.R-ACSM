import { describe, expect, it } from "vitest";

import { BOOT_LINES, ORB_STYLE, projectPoint, spherePoints, waveformScale } from "./particle-orb";

describe("spherePoints", () => {
  it("spreads points on the unit sphere", () => {
    const points = spherePoints(120);
    expect(points).toHaveLength(120);
    for (const point of points) {
      expect(Math.hypot(point.x, point.y, point.z)).toBeCloseTo(1, 5);
    }
  });

  it("handles a single point", () => {
    expect(spherePoints(1)).toHaveLength(1);
  });
});

describe("projectPoint", () => {
  it("keeps depth within -1..1 while rotating", () => {
    for (const point of spherePoints(40)) {
      for (const angle of [0, 1.3, 3.1, 6.0]) {
        const projected = projectPoint(point, angle);
        expect(projected.depth).toBeGreaterThanOrEqual(-1.0001);
        expect(projected.depth).toBeLessThanOrEqual(1.0001);
      }
    }
  });

  it("a full turn returns to the same projection", () => {
    const point = spherePoints(10)[3];
    const a = projectPoint(point, 0.7);
    const b = projectPoint(point, 0.7 + Math.PI * 2);
    expect(b.x).toBeCloseTo(a.x, 6);
    expect(b.y).toBeCloseTo(a.y, 6);
  });
});

describe("waveformScale", () => {
  it("idles near 1 in silence and swells with voice level", () => {
    expect(waveformScale(0, 0, 0)).toBeGreaterThanOrEqual(1);
    expect(waveformScale(0, 0, 0)).toBeLessThan(1.1);
    expect(waveformScale(1, 0, 0.4)).toBeGreaterThan(1.2);
  });

  it("clamps out-of-range levels", () => {
    expect(waveformScale(5, 0, 0)).toBe(waveformScale(1, 0, 0));
    expect(waveformScale(-2, 0, 0)).toBe(waveformScale(0, 0, 0));
  });
});

describe("orb vocabulary", () => {
  it("thinking spins faster than idle; speaking is amber", () => {
    expect(ORB_STYLE.thinking.spin).toBeGreaterThan(ORB_STYLE.online.spin);
    expect(ORB_STYLE.speaking.tint).toBe("248 184 48");
  });

  it("boot sequence mentions the DATABASE and ends ready", () => {
    expect(BOOT_LINES.some((line) => line.includes("DATABASE"))).toBe(true);
    expect(BOOT_LINES[BOOT_LINES.length - 1]).toBe("pronto.");
  });
});
