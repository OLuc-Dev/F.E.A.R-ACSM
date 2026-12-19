import { useEffect, useRef } from "react";

import { claimDueReminders, listReminders, type DueReminder } from "@/lib/api";

// Timers/reminders set by voice come due on the server; the open panel polls
// for them and speaks each one. Claiming on the server marks delivery, so a
// second window never repeats an announcement, and one that came due while
// the window was closed is spoken at the next opening.
export const REMINDER_POLL_MS = 5_000;

/** One spoken line for everything that came due together. */
export function reminderAnnouncement(due: DueReminder[]): string {
  return due.map((item) => item.announcement).join(" ");
}

/**
 * Poll while `active`; never claim while `hold` (F.E.A.R. or the user is
 * talking) — the reminder waits on the server and lands in the next quiet
 * moment instead of talking over anyone.
 */
export function useDueReminders({
  active,
  hold,
  onDue,
  onPending,
  pollMs = REMINDER_POLL_MS,
}: {
  active: boolean;
  hold: boolean;
  onDue: (announcement: string) => void;
  onPending?: (next: DueReminder | null) => void;
  pollMs?: number;
}) {
  const holdRef = useRef(hold);
  holdRef.current = hold;
  const onDueRef = useRef(onDue);
  onDueRef.current = onDue;
  const onPendingRef = useRef(onPending);
  onPendingRef.current = onPending;

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (!holdRef.current) {
        try {
          const due = await claimDueReminders();
          if (!stopped && due.length > 0) {
            onDueRef.current(reminderAnnouncement(due));
          }
        } catch {
          // Backend briefly unreachable: the reminder stays unclaimed.
        }
      }
      // The countdown chip follows the soonest pending reminder.
      try {
        const pending = await listReminders();
        if (!stopped) onPendingRef.current?.(pending[0] ?? null);
      } catch {
        // Keep the last known chip rather than flickering it away.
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
