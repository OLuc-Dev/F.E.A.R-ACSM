"use client";

import { EyeOff } from "lucide-react";

/**
 * Private mode, floating over the panel above the routine/reminder chips.
 * On, it stays unmistakable — violet, "nada é gravado" — because a private
 * conversation must never look like a recorded one; a click turns it off.
 * Off, it shrinks to a discreet ghost button that turns it on.
 */
export function PrivateModeChip({
  enabled,
  onToggle,
}: {
  enabled: boolean;
  onToggle: (enabled: boolean) => void;
}) {
  if (!enabled) {
    return (
      <button
        type="button"
        onClick={() => onToggle(true)}
        aria-label="Ligar o modo privado (nada é gravado na memória)"
        title="Modo privado: nada é gravado na memória"
        className="fixed bottom-48 left-1/2 z-50 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-overlay/10 bg-card/40 px-2.5 py-1 text-xs text-muted-foreground opacity-50 backdrop-blur-xl transition-opacity hover:opacity-100"
      >
        <EyeOff className="size-3.5" aria-hidden />
        <span>privado</span>
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onToggle(false)}
      aria-label="Modo privado ligado, nada é gravado — clique para desligar"
      title="Clique para desligar o modo privado"
      className="fixed bottom-48 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2 rounded-full border border-violet-300/40 bg-violet-500/25 px-3 py-1.5 text-xs font-medium text-violet-100 backdrop-blur-xl"
    >
      <EyeOff className="size-3.5 text-violet-200" aria-hidden />
      <span>Modo privado — nada é gravado</span>
    </button>
  );
}
