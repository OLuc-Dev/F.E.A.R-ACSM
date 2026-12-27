"use client";

import { useEffect, useState } from "react";

import { BOOT_LINES } from "@/lib/particle-orb";

const LINE_MS = 170;
const HOLD_MS = 420;

/**
 * BIOS/DATABASE boot overlay (Lucas's video 1, idea #3): log lines climb a
 * black terminal for ~1.6s when the panel opens, then it fades away. Click
 * or any key skips it; reduced-motion users never see it. Pure decoration —
 * it never blocks input longer than the animation, and the app underneath
 * is already mounted and working.
 */
export function BootSequence() {
  const [visibleLines, setVisibleLines] = useState(0);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setDone(true);
      return;
    }
    const timers: number[] = [];
    BOOT_LINES.forEach((_, index) => {
      timers.push(window.setTimeout(() => setVisibleLines(index + 1), LINE_MS * (index + 1)));
    });
    timers.push(window.setTimeout(() => setDone(true), LINE_MS * BOOT_LINES.length + HOLD_MS));
    const skip = () => setDone(true);
    window.addEventListener("pointerdown", skip);
    window.addEventListener("keydown", skip);
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      window.removeEventListener("pointerdown", skip);
      window.removeEventListener("keydown", skip);
    };
  }, []);

  if (done) return null;
  return (
    <div
      aria-hidden
      className="boot-scanlines pointer-events-none fixed inset-0 z-[90] flex items-center justify-center bg-black"
    >
      <div className="w-[min(34rem,88vw)] font-mono text-[13px] leading-6 text-emerald-300 [text-shadow:0_0_8px_rgba(52,255,140,0.55)]">
        <p className="mb-3 text-2xl font-bold tracking-[0.35em]">DATABASE</p>
        {BOOT_LINES.slice(0, visibleLines).map((line) => (
          <p key={line}>
            <span className="text-emerald-500">&gt; </span>
            {line}
          </p>
        ))}
        <span className="boot-cursor">▊</span>
      </div>
    </div>
  );
}
