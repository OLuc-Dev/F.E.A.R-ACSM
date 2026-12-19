import { describe, expect, it } from "vitest";

import { REMINDER_POLL_MS, reminderAnnouncement } from "@/lib/reminders";

describe("reminderAnnouncement", () => {
  it("joins everything that came due into one spoken line", () => {
    expect(
      reminderAnnouncement([
        { id: "1", label: "tirar a roupa", due_at: 1, announcement: "Lembrete: tirar a roupa." },
        { id: "2", label: "", due_at: 2, announcement: "O timer acabou." },
      ]),
    ).toBe("Lembrete: tirar a roupa. O timer acabou.");
  });

  it("polls often enough that a timer feels on time", () => {
    expect(REMINDER_POLL_MS).toBeLessThanOrEqual(5_000);
  });
});

import { countdownLabel } from "@/components/ui/reminder-chip";

describe("countdownLabel", () => {
  it("counts down in the unit that fits", () => {
    const now = 1_000_000_000_000;
    expect(countdownLabel(now / 1000 + 45, now)).toBe("em 45s");
    expect(countdownLabel(now / 1000 + 12 * 60, now)).toBe("em 12min");
    expect(countdownLabel(now / 1000 + 65 * 60, now)).toBe("em 1h05");
  });
});
