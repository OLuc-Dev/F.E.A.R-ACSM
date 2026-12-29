import { describe, expect, it } from "vitest";

import { asProactiveMode, shouldApplyProactive } from "@/lib/routines";
import type { RoutineState } from "@/lib/api";

const state = (active: string, proactive_mode: string): RoutineState => ({
  active,
  label: active ? `o modo ${active}` : "",
  proactive_mode,
});

describe("asProactiveMode", () => {
  it("accepts the three modes and rejects anything else", () => {
    expect(asProactiveMode("silencioso")).toBe("silencioso");
    expect(asProactiveMode("sussurro")).toBe("sussurro");
    expect(asProactiveMode("fala")).toBe("fala");
    expect(asProactiveMode("gritando")).toBeNull();
    expect(asProactiveMode("")).toBeNull();
  });
});

describe("shouldApplyProactive", () => {
  it("applies on the first poll only while a routine is active", () => {
    expect(shouldApplyProactive(null, state("foco", "silencioso"))).toBe("silencioso");
    expect(shouldApplyProactive(null, state("", "fala"))).toBeNull();
  });

  it("applies when a routine switches the mode by voice", () => {
    expect(shouldApplyProactive(state("", "fala"), state("foco", "silencioso"))).toBe("silencioso");
    expect(shouldApplyProactive(state("foco", "silencioso"), state("", "fala"))).toBe("fala");
  });

  it("does not fight a manual cycle when the server state is unchanged", () => {
    expect(shouldApplyProactive(state("foco", "silencioso"), state("foco", "silencioso"))).toBeNull();
  });

  it("ignores an invalid server mode", () => {
    expect(shouldApplyProactive(state("", "fala"), state("foco", "gritando"))).toBeNull();
  });
});
