"use client";

import { Sparkles } from "lucide-react";

/**
 * The active named routine ("o modo foco"), floating over the panel like the
 * reminder countdown chip — a routine switched by voice stays visible, not
 * just heard. Renders nothing when no routine is active.
 */
export function RoutineChip({ label }: { label: string }) {
  if (!label) return null;
  return (
    <div className="fixed bottom-36 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2 rounded-full border border-overlay/10 bg-card/70 px-3 py-1.5 text-xs text-muted-foreground backdrop-blur-xl">
      <Sparkles className="size-3.5 text-emerald-300" aria-hidden />
      <span>{label} ativo</span>
    </div>
  );
}
