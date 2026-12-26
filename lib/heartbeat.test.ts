import { describe, expect, it } from "vitest";

import { HEARTBEAT_POLL_MS } from "@/lib/heartbeat";

describe("heartbeat polling", () => {
  it("polls rarely enough to stay a presence, often enough to pre-warn", () => {
    // The server's shortest pre-warning window is 15 minutes; a poll a
    // minute lands well inside it without chattering at the backend.
    expect(HEARTBEAT_POLL_MS).toBeGreaterThanOrEqual(30_000);
    expect(HEARTBEAT_POLL_MS).toBeLessThanOrEqual(120_000);
  });
});
