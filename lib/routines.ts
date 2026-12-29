import { useEffect, useRef, useState } from "react";

import { getRoutineState, type RoutineState } from "@/lib/api";
import type { ProactiveMode } from "@/lib/gaze";

// Named routines ("modo trabalho/foco/descanso") are switched by voice on the
// server; the panel polls the state so it can show the active routine and
// follow the proactive mode the routine set (silencioso/sussurro/fala).
export const ROUTINE_POLL_MS = 5_000;

export function asProactiveMode(value: string): ProactiveMode | null {
  return value === "silencioso" || value === "sussurro" || value === "fala" ? value : null;
}

/**
 * Whether a polled state should move the panel's proactive mode: when the
 * server value changed since the last poll (a routine switched by voice), or
 * on the first poll while a routine is already active (restart mid-routine).
 * A manual cycle in the panel is not fought: the server value does not move
 * until the next routine change.
 */
export function shouldApplyProactive(
  previous: RoutineState | null,
  next: RoutineState,
): ProactiveMode | null {
  const mode = asProactiveMode(next.proactive_mode);
  if (!mode) return null;
  if (previous === null) return next.active ? mode : null;
  return previous.proactive_mode !== next.proactive_mode || previous.active !== next.active ? mode : null;
}

/** Poll while `active`; report the routine label and proactive changes. */
export function useRoutine({
  active,
  onProactive,
  pollMs = ROUTINE_POLL_MS,
}: {
  active: boolean;
  onProactive: (mode: ProactiveMode) => void;
  pollMs?: number;
}): string {
  const [label, setLabel] = useState("");
  const previousRef = useRef<RoutineState | null>(null);
  const onProactiveRef = useRef(onProactive);
  onProactiveRef.current = onProactive;

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const state = await getRoutineState();
        if (!stopped) {
          const mode = shouldApplyProactive(previousRef.current, state);
          previousRef.current = state;
          setLabel(state.active ? state.label : "");
          if (mode) onProactiveRef.current(mode);
        }
      } catch {
        // Backend briefly unreachable: keep the last known routine.
      }
      if (!stopped) timer = setTimeout(tick, pollMs);
    };
    void tick();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [active, pollMs]);

  return label;
}
