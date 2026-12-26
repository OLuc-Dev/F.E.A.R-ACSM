import { useEffect, useRef } from "react";

import { claimHeartbeat } from "@/lib/api";

// The heartbeat: while the panel is open, a quiet checklist on the server
// (reminder about to come due, commitment starting soon) may earn one short
// pre-warning. The server owns the policy — quiet hours, one announcement
// per 45 minutes, each moment pre-warned once — so this side only polls and
// delivers. A minute between polls is plenty for a 15/30-minute window.
export const HEARTBEAT_POLL_MS = 60_000;

/**
 * Poll while `active`; never claim while `hold` (F.E.A.R. or the user is
 * talking) — the pre-warning waits on the server and lands in the next
 * quiet moment instead of talking over anyone.
 */
export function useHeartbeat({
  active,
  hold,
  onAnnouncement,
  pollMs = HEARTBEAT_POLL_MS,
}: {
  active: boolean;
  hold: boolean;
  onAnnouncement: (text: string) => void;
  pollMs?: number;
}) {
  const holdRef = useRef(hold);
  holdRef.current = hold;
  const onAnnouncementRef = useRef(onAnnouncement);
  onAnnouncementRef.current = onAnnouncement;

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (!holdRef.current) {
        try {
          const heartbeat = await claimHeartbeat();
          const text = heartbeat.text.trim();
          if (!stopped && heartbeat.enabled && text) {
            onAnnouncementRef.current(text);
          }
        } catch {
          // Backend briefly unreachable: nothing claimed, try next poll.
        }
      }
      if (!stopped) timer = setTimeout(tick, pollMs);
    };
    timer = setTimeout(tick, pollMs);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [active, pollMs]);
}
