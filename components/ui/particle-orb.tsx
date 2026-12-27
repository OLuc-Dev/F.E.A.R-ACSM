"use client";

import { type RefObject, useEffect, useMemo, useRef } from "react";

import { ORB_STYLE, type OrbStatus, projectPoint, spherePoints, waveformScale } from "@/lib/particle-orb";
import { isPageShown } from "@/lib/page-visibility";

const PARTICLES = 420;
const BARS = 72;

/**
 * F.E.A.R.'s face as a particle orb (Lucas's video 2): a rotating sphere of
 * points that breathes in silence, spins up while thinking, turns amber
 * while speaking, and wears a circular waveform that reacts to the live
 * voice level — his in cyan, F.E.A.R.'s in amber. Canvas 2D, no new
 * dependency; animated outside React and idle while the window is hidden.
 */
export function ParticleOrb({
  status,
  inputLevel,
  outputLevel,
  className,
}: {
  status: OrbStatus;
  /** Lucas's microphone loudness (RMS, 0–1), read every frame. */
  inputLevel?: RefObject<number>;
  /** F.E.A.R.'s voice loudness (0 where it can't be measured). */
  outputLevel?: () => number;
  className?: string;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const statusRef = useRef(status);
  statusRef.current = status;
  const points = useMemo(() => spherePoints(PARTICLES), []);
  const phases = useMemo(() => Array.from({ length: BARS }, (_, i) => (i * 2.39996) % (Math.PI * 2)), []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    let frame = 0;
    let angle = 0;
    let last = performance.now();
    let level = 0;

    const draw = (now: number) => {
      frame = requestAnimationFrame(draw);
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      if (!isPageShown()) return;

      const rect = canvas.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const width = Math.round(rect.width * dpr);
      const height = Math.round(rect.height * dpr);
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }

      const style = ORB_STYLE[statusRef.current];
      const speaking = statusRef.current === "speaking";
      const raw = speaking ? (outputLevel?.() ?? 0) : (inputLevel?.current ?? 0);
      // Smooth the level so the ring swells instead of jittering.
      level += (Math.min(1, Math.max(0, raw)) - level) * Math.min(1, dt * 14);
      if (!reduced) angle += style.spin * dt * (1 + level * 1.6);

      const time = now / 1000;
      const breath = reduced ? 1 : 1 + 0.03 * style.breath * Math.sin(time * 1.6);
      const cx = width / 2;
      const cy = height / 2;
      const radius = Math.min(width, height) * 0.3 * breath * (1 + level * 0.08);

      ctx.clearRect(0, 0, width, height);

      // Soft core glow.
      const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, radius * 1.7);
      glow.addColorStop(0, `rgb(${style.tint} / ${0.16 + level * 0.22})`);
      glow.addColorStop(1, `rgb(${style.tint} / 0)`);
      ctx.fillStyle = glow;
      ctx.beginPath();
      ctx.arc(cx, cy, radius * 1.7, 0, Math.PI * 2);
      ctx.fill();

      // Circular waveform ring around the orb (idea #8).
      ctx.lineCap = "round";
      for (let i = 0; i < BARS; i += 1) {
        const theta = (i / BARS) * Math.PI * 2 + angle * 0.15;
        const scale = waveformScale(level, phases[i], reduced ? 0 : time);
        const inner = radius * 1.22;
        const outer = radius * 1.22 * scale + radius * 0.02;
        ctx.strokeStyle = `rgb(${style.tint} / ${0.25 + level * 0.65})`;
        ctx.lineWidth = Math.max(1, radius * 0.012);
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(theta) * inner, cy + Math.sin(theta) * inner);
        ctx.lineTo(cx + Math.cos(theta) * outer, cy + Math.sin(theta) * outer);
        ctx.stroke();
      }

      // The particle sphere, far points dimmer and smaller than near ones.
      const projected = points.map((point) => projectPoint(point, angle)).sort((a, b) => a.depth - b.depth);
      for (const point of projected) {
        const nearness = (point.depth + 1) / 2;
        const size = radius * (0.006 + nearness * 0.014) * (1 + level * 0.7);
        ctx.fillStyle = `rgb(${style.tint} / ${0.12 + nearness * 0.8})`;
        ctx.beginPath();
        ctx.arc(cx + point.x * radius, cy + point.y * radius, size, 0, Math.PI * 2);
        ctx.fill();
      }
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [inputLevel, outputLevel, phases, points]);

  return (
    <canvas
      ref={canvasRef}
      role="img"
      aria-label="Presença do F.E.A.R."
      className={className ?? "h-full w-full"}
    />
  );
}
