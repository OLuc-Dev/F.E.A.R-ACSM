import { describe, expect, it } from "vitest";

import { createWakeGate, parseWake } from "./wake-word";

describe("parseWake", () => {
  it("strips the name and keeps the command", () => {
    expect(parseWake("Fear, que horas são?")).toEqual({ woke: true, command: "que horas são?" });
    expect(parseWake("ei Fear abre o Spotify")).toEqual({ woke: true, command: "abre o Spotify" });
    expect(parseWake("F.E.A.R. me lembra em 5 minutos")).toEqual({
      woke: true,
      command: "me lembra em 5 minutos",
    });
  });

  it("only the name wakes with an empty command", () => {
    expect(parseWake("Fear")).toEqual({ woke: true, command: "" });
    expect(parseWake("ô, Fear!")).toEqual({ woke: true, command: "" });
  });

  it("speech not addressed to F.E.A.R. does not wake it", () => {
    expect(parseWake("que horas são?").woke).toBe(false);
    expect(parseWake("o fear factor é um programa").woke).toBe(false);
    expect(parseWake("sem medo de nada").woke).toBe(false);
  });
});

describe("createWakeGate", () => {
  it("ignores room talk until called, then keeps a conversation window", () => {
    const gate = createWakeGate(45_000);
    expect(gate.accept("passa o controle aí", 0)).toBeNull();
    expect(gate.accept("Fear, que horas são?", 1_000)).toBe("que horas são?");
    // Follow-ups inside the window need no name, and extend it.
    expect(gate.accept("e amanhã?", 40_000)).toBe("e amanhã?");
    expect(gate.accept("ainda aí?", 80_000)).toBe("ainda aí?");
    // After a quiet stretch longer than the window, the name is needed again.
    expect(gate.accept("que horas são?", 200_000)).toBeNull();
  });

  it("saying only the name opens the window for the next sentence", () => {
    const gate = createWakeGate(45_000);
    expect(gate.accept("Fear", 0)).toBe("");
    expect(gate.isAwake(1_000)).toBe(true);
    expect(gate.accept("abre o Spotify", 2_000)).toBe("abre o Spotify");
  });

  it("reset closes the window", () => {
    const gate = createWakeGate(45_000);
    gate.accept("Fear, oi", 0);
    gate.reset();
    expect(gate.accept("oi de novo", 1_000)).toBeNull();
  });
});
