"use client";

import { useEffect, useState } from "react";
import { Timer } from "lucide-react";

import type { DueReminder } from "@/lib/api";

/** "19:42" for a clock reminder, "em 12min" / "em 1h05" while it counts down. */
export function countdownLabel(dueAtSeconds: number, nowMs: number): string {
  const remaining = Math.max(0, Math.round(dueAtSeconds - nowMs / 1000));
  if (remaining < 60) return `em ${remaining}s`;
  const minutes = Math.floor(remaining / 60);
  if (minutes < 60) return `em ${minutes}min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `em ${hours}h${String(minutes % 60).padStart(2, "0")}`;
  return `em ${Math.floor(hours / 24)}d`;
}

/**
 * The next reminder, floating over the panel with a live countdown — the
 * HUD showing its work, so a timer set by voice is visible, not just heard.
 * Renders nothing when no reminder is pending.
 */
export function ReminderChip({ next }: { next: DueReminder | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!next) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [next]);
  if (!next) return null;
  return (
    <div className="fixed bottom-24 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2 rounded-full border border-overlay/10 bg-card/70 px-3 py-1.5 text-xs text-muted-foreground backdrop-blur-xl">
      <Timer className="size-3.5 text-amber-300" aria-hidden />
      <span>
        {next.label || "timer"} · {countdownLabel(next.due_at, now)}
      </span>
    </div>
  );
}
