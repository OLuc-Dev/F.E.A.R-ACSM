import { describe, expect, it } from "vitest";

import { BRIEFING_GAP_MS, shouldBrief, withVersionNote } from "@/lib/briefing";

describe("shouldBrief", () => {
  const morning = new Date(2026, 11, 20, 10, 4);

  it("briefs when it never has", () => {
    expect(shouldBrief(null, morning)).toBe(true);
  });

  it("stays quiet on the same day inside the gap", () => {
    const last = morning.getTime() - (BRIEFING_GAP_MS - 60_000);
    expect(shouldBrief(last, morning)).toBe(false);
  });

  it("briefs again on the same day once the gap is met", () => {
    const last = morning.getTime() - BRIEFING_GAP_MS;
    expect(shouldBrief(last, morning)).toBe(true);
  });

  it("briefs on a new local day even inside the gap", () => {
    const lateNight = new Date(2026, 11, 20, 23, 30);
    const afterMidnight = new Date(2026, 11, 21, 0, 30);
    expect(shouldBrief(lateNight.getTime(), afterMidnight)).toBe(true);
  });
});

describe("withVersionNote", () => {
  it("notes an update since the last briefing", () => {
    expect(withVersionNote("Bom dia.", "1.2.0", "1.1.0")).toBe(
      "Bom dia. Atualizei pra versão 1.2.0 desde a última vez.",
    );
  });

  it("leaves the text alone when the version is the same or unknown", () => {
    expect(withVersionNote("Bom dia.", "1.2.0", "1.2.0")).toBe("Bom dia.");
    expect(withVersionNote("Bom dia.", "1.2.0", "")).toBe("Bom dia.");
    expect(withVersionNote("Bom dia.", "", "1.1.0")).toBe("Bom dia.");
  });
});
