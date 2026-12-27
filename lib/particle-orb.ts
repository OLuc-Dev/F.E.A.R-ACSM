/**
 * Pure math for the particle orb (idea #1/#8 from Lucas's reference videos):
 * a sphere of points that rotates and breathes, wrapped by a circular
 * waveform that swells with whoever is talking. Kept dependency-free and
 * testable; the canvas component only paints what these functions return.
 */

export type OrbStatus = "online" | "listening" | "thinking" | "speaking" | "error";

export interface OrbStyle {
  /** "r g b" triple, matching the reactor core's signal vocabulary. */
  tint: string;
  /** Base rotation speed, radians per second. */
  spin: number;
  /** How strongly the sphere pulses even in silence (0–1). */
  breath: number;
}

// Same vocabulary as the rest of the console: cyan = ready/listening,
// sky = working, amber = F.E.A.R.'s own voice, rose = error.
export const ORB_STYLE: Record<OrbStatus, OrbStyle> = {
  online: { tint: "103 232 249", spin: 0.12, breath: 0.35 },
  listening: { tint: "56 189 248", spin: 0.2, breath: 0.55 },
  thinking: { tint: "125 211 252", spin: 0.85, breath: 0.7 },
  speaking: { tint: "248 184 48", spin: 0.35, breath: 0.8 },
  error: { tint: "251 113 133", spin: 0.05, breath: 0.2 },
};

export interface SpherePoint {
  x: number;
  y: number;
  z: number;
}

/** Evenly spread points on a unit sphere (Fibonacci lattice). */
export function spherePoints(count: number): SpherePoint[] {
  const points: SpherePoint[] = [];
  const golden = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < count; i += 1) {
    const y = count === 1 ? 0 : 1 - (i / (count - 1)) * 2;
    const ring = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = golden * i;
    points.push({ x: Math.cos(theta) * ring, y, z: Math.sin(theta) * ring });
  }
  return points;
}

export interface ProjectedPoint {
  /** Screen offset from the orb centre, in units of the orb radius. */
  x: number;
  y: number;
  /** Depth after rotation: -1 (far) … 1 (near), for size/alpha. */
  depth: number;
}

/** Rotate a sphere point around the vertical axis (plus a slight tilt). */
export function projectPoint(point: SpherePoint, angle: number, tilt = 0.35): ProjectedPoint {
  const cosA = Math.cos(angle);
  const sinA = Math.sin(angle);
  const x = point.x * cosA + point.z * sinA;
  const z = -point.x * sinA + point.z * cosA;
  const cosT = Math.cos(tilt);
  const sinT = Math.sin(tilt);
  const y = point.y * cosT - z * sinT;
  const depth = point.y * sinT + z * cosT;
  return { x, y, depth };
}

/**
 * Radius multiplier for one waveform bar: a quiet idle ripple plus the live
 * voice level, phase-scattered so the ring ripples instead of pulsing as one.
 */
export function waveformScale(level: number, phase: number, time: number): number {
  const clamped = Math.min(1, Math.max(0, level));
  const ripple = 0.04 * (0.5 + 0.5 * Math.sin(time * 2.2 + phase));
  return 1 + ripple + clamped * (0.35 + 0.3 * Math.sin(time * 9 + phase * 3));
}

/** Boot lines for the DATABASE sequence (idea #3), shown in order. */
export const BOOT_LINES: readonly string[] = [
  "F.E.A.R. BIOS v2.7 — presença silenciosa",
  "DATABASE ............ conectado",
  "memória persistente . carregada",
  "percepção ........... palmas / olhar / voz",
  'wake word ........... "Fear"',
  "orbe de partículas .. online",
  "pronto.",
];
