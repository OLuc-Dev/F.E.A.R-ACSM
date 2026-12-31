import { useCallback, useEffect, useState } from "react";

import { getPrivateMode, setPrivateMode } from "@/lib/api";

// Private mode ("modo privado") is switched by voice on the server; the
// panel polls the state so the chip always tells the truth about whether
// anything is being recorded, and can flip it with a click.
export const PRIVATE_MODE_POLL_MS = 5_000;

/** Poll while `active`; `setEnabled` flips it server-side and follows the reply. */
export function usePrivateMode({
  active,
  pollMs = PRIVATE_MODE_POLL_MS,
}: {
  active: boolean;
  pollMs?: number;
}): { enabled: boolean; setEnabled: (enabled: boolean) => void } {
  const [enabled, setEnabledState] = useState(false);

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const state = await getPrivateMode();
        if (!stopped) setEnabledState(state.enabled);
      } catch {
        // Backend briefly unreachable: keep the last known state.
      }
      if (!stopped) timer = setTimeout(tick, pollMs);
    };
    void tick();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [active, pollMs]);

  const setEnabled = useCallback((next: boolean) => {
    // Optimistic: the chip answers the click at once; the server reply (or
    // the next poll) corrects it if the flip was refused.
    setEnabledState(next);
    void setPrivateMode(next)
      .then((state) => setEnabledState(state.enabled))
      .catch(() => undefined);
  }, []);

  return { enabled, setEnabled };
}
