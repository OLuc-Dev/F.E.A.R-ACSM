import { useCallback, useEffect, useRef, useState } from "react";

import {
  clickSampleWorthLearning,
  ConfusionDetector,
  EyeContact,
  fuseGaze,
  type GazePoint,
  InterestTracker,
  type InterestEvent,
} from "@/lib/gaze";
import {
  type Calibration,
  type CalibrationSample,
  extractGazeFeatures,
  fitCalibration,
  predictGaze,
  validationError,
  type VisualAttention,
} from "@/lib/visual-attention";

export type GazeMode = "off" | "mouse" | "eye";
export const GAZE_MODE_LABEL: Record<GazeMode, string> = {
  off: "desligado",
  mouse: "mouse",
  eye: "olho + mouse",
};

const MODE_KEY = "fear.gaze.mode";
const CALIBRATION_KEY = "fear.gaze.calibration";

export function loadGazeMode(): GazeMode {
  try {
    const saved = window.localStorage.getItem(MODE_KEY);
    return saved === "mouse" || saved === "eye" ? saved : "off";
  } catch {
    return "off";
  }
}

export function saveGazeMode(mode: GazeMode): void {
  try {
    window.localStorage.setItem(MODE_KEY, mode);
  } catch {
    // Storage unavailable: the choice lasts for this session.
  }
}

export function nextGazeMode(mode: GazeMode): GazeMode {
  return mode === "off" ? "mouse" : mode === "mouse" ? "eye" : "off";
}

interface StoredCalibration {
  calibration: Calibration;
  errorPx: number;
  width: number;
  height: number;
  samples: CalibrationSample[];
}

function loadCalibration(): StoredCalibration | null {
  try {
    const raw = window.localStorage.getItem(CALIBRATION_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw) as StoredCalibration;
    // A different window size is a different screen geometry: recalibrate.
    if (stored.width !== window.innerWidth || stored.height !== window.innerHeight) return null;
    return stored;
  } catch {
    return null;
  }
}

function saveCalibration(stored: StoredCalibration): void {
  try {
    window.localStorage.setItem(CALIBRATION_KEY, JSON.stringify(stored));
  } catch {
    // Storage unavailable: calibration lasts for this session.
  }
}

// Nine calibration points, four validation points, as fractions of the window.
const CALIBRATION_POINTS: [number, number][] = [
  [0.1, 0.12],
  [0.5, 0.12],
  [0.9, 0.12],
  [0.1, 0.5],
  [0.5, 0.5],
  [0.9, 0.5],
  [0.1, 0.88],
  [0.5, 0.88],
  [0.9, 0.88],
];
const VALIDATION_POINTS: [number, number][] = [
  [0.3, 0.3],
  [0.7, 0.3],
  [0.3, 0.7],
  [0.7, 0.7],
];
const FRAMES_PER_POINT = 8;
const SETTLE_MS = 600;

export interface CalibrationState {
  phase: "calibrating" | "validating";
  /** Where to look now, in viewport CSS pixels. */
  x: number;
  y: number;
  index: number;
  total: number;
}

interface Options {
  mode: GazeMode;
  /** The page is shown; hiding it turns the camera off. */
  visible: boolean;
  onInterest: (event: InterestEvent) => void;
  onConfusion: () => void;
  onEyeContact: () => void;
  /** F.E.A.R.'s panel on screen, for eye contact (null: no panel visible). */
  panelRect: () => { left: number; top: number; right: number; bottom: number } | null;
  /** Every fused point, for the avatar's eyes (normalized -1..1). */
  onPoint?: (point: { x: number; y: number } | null) => void;
  onNotice?: (message: string) => void;
}

/**
 * Gaze in the main panel: mouse dwell, or webcam eye tracking fused with the
 * mouse after a short calibration. Frames never leave this page — the
 * MediaPipe worker returns landmarks, features become coordinates, and only
 * coordinates (never video) reach the rest of the app. Turning the mode off
 * or hiding the page stops the camera tracks immediately.
 */
export function useGaze({
  mode,
  visible,
  onInterest,
  onConfusion,
  onEyeContact,
  panelRect,
  onPoint,
  onNotice,
}: Options) {
  const [cameraOn, setCameraOn] = useState(false);
  const [calibration, setCalibration] = useState<CalibrationState | null>(null);
  const [errorPx, setErrorPx] = useState<number | null>(null);
  const [needsCalibration, setNeedsCalibration] = useState(false);

  const callbacks = useRef({ onInterest, onConfusion, onEyeContact, panelRect, onPoint, onNotice });
  callbacks.current = { onInterest, onConfusion, onEyeContact, panelRect, onPoint, onNotice };

  const mouseRef = useRef<{ x: number; y: number; movedAt: number } | null>(null);
  const eyeRef = useRef<{ x: number; y: number; t: number } | null>(null);
  const featuresRef = useRef<number[] | null>(null);
  const storedRef = useRef<StoredCalibration | null>(null);
  const latestRef = useRef<GazePoint | null>(null);
  const interestRef = useRef(new InterestTracker());
  const confusionRef = useRef(new ConfusionDetector());
  const contactRef = useRef(new EyeContact());
  const collectRef = useRef<{
    phase: "calibrating" | "validating";
    index: number;
    since: number;
    frames: number[][];
    training: CalibrationSample[];
    validation: CalibrationSample[];
  } | null>(null);

  const emit = useCallback((now: number) => {
    const stored = storedRef.current;
    const eye =
      eyeRef.current && now - eyeRef.current.t < 1500 ? { x: eyeRef.current.x, y: eyeRef.current.y } : null;
    const fused = fuseGaze(eye, mouseRef.current, now, stored?.errorPx ?? 120);
    if (!fused) return;
    latestRef.current = fused;
    callbacks.current.onPoint?.({
      x: (fused.x / Math.max(1, window.innerWidth)) * 2 - 1,
      y: (fused.y / Math.max(1, window.innerHeight)) * 2 - 1,
    });
    const interest = interestRef.current.update(fused, mouseRef.current);
    if (interest) callbacks.current.onInterest(interest);
    if (confusionRef.current.update(fused)) callbacks.current.onConfusion();
    if (contactRef.current.update(fused, callbacks.current.panelRect())) {
      callbacks.current.onEyeContact();
    }
  }, []);

  // Mouse + typing + clicks, in both modes (the mouse corroborates the eye).
  useEffect(() => {
    if (mode === "off" || !visible) return;
    const onMove = (event: MouseEvent) => {
      mouseRef.current = { x: event.clientX, y: event.clientY, movedAt: performance.now() };
      emit(performance.now());
    };
    const onKey = () => interestRef.current.noteTyping(performance.now());
    const onClick = (event: MouseEvent) => {
      // Clicks teach the eye model, cautiously (see clickSampleWorthLearning).
      const stored = storedRef.current;
      const features = featuresRef.current;
      if (mode !== "eye" || !stored || !features || collectRef.current) return;
      const predicted = predictGaze(stored.calibration, features);
      if (!clickSampleWorthLearning(predicted, { x: event.clientX, y: event.clientY }, stored.errorPx))
        return;
      const samples = [...stored.samples, { features, x: event.clientX, y: event.clientY }].slice(-60);
      const refit = fitCalibration(samples);
      if (!refit) return;
      storedRef.current = { ...stored, calibration: refit, samples };
      saveCalibration(storedRef.current);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("keydown", onKey);
    window.addEventListener("click", onClick);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("click", onClick);
    };
  }, [mode, visible, emit]);

  const finishCalibration = useCallback(() => {
    const collect = collectRef.current;
    collectRef.current = null;
    setCalibration(null);
    if (!collect) return;
    const fitted = fitCalibration(collect.training);
    if (!fitted) {
      callbacks.current.onNotice?.(
        "Não consegui calibrar o olhar. Tente de novo, com o rosto bem iluminado.",
      );
      setNeedsCalibration(true);
      return;
    }
    const error = validationError(fitted, collect.validation);
    const limit = Math.min(window.innerWidth, window.innerHeight) * 0.12;
    if (!Number.isFinite(error) || error > limit) {
      callbacks.current.onNotice?.(
        "A calibração do olhar ficou imprecisa demais. Tente de novo, mantendo a cabeça parada.",
      );
      setNeedsCalibration(true);
      return;
    }
    const stored: StoredCalibration = {
      calibration: fitted,
      errorPx: Math.round(error),
      width: window.innerWidth,
      height: window.innerHeight,
      samples: collect.training,
    };
    storedRef.current = stored;
    saveCalibration(stored);
    setErrorPx(stored.errorPx);
    setNeedsCalibration(false);
    callbacks.current.onNotice?.(`Olhar calibrado (erro médio de ${stored.errorPx}px).`);
  }, []);

  const startCalibration = useCallback(() => {
    collectRef.current = {
      phase: "calibrating",
      index: 0,
      since: performance.now(),
      frames: [],
      training: [],
      validation: [],
    };
    const [fx, fy] = CALIBRATION_POINTS[0];
    setCalibration({
      phase: "calibrating",
      x: fx * window.innerWidth,
      y: fy * window.innerHeight,
      index: 0,
      total: CALIBRATION_POINTS.length + VALIDATION_POINTS.length,
    });
  }, []);

  const cancelCalibration = useCallback(() => {
    collectRef.current = null;
    setCalibration(null);
  }, []);

  // The webcam eye tracker, only in eye mode while the page is shown.
  useEffect(() => {
    if (mode !== "eye" || !visible) {
      setCameraOn(false);
      eyeRef.current = null;
      return;
    }
    let closed = false;
    let tracker: { start(video: HTMLVideoElement): Promise<void>; stop(): void; close(): void } | null = null;
    const video = document.createElement("video");
    storedRef.current = loadCalibration();
    setErrorPx(storedRef.current?.errorPx ?? null);
    setNeedsCalibration(storedRef.current === null);

    void (async () => {
      try {
        const { createAttentionTracker } = await import("@/lib/attention-tracker");
        if (closed) return;
        tracker = await createAttentionTracker(
          (t, landmarks) => {
            const features = landmarks ? extractGazeFeatures(landmarks) : null;
            featuresRef.current = features;
            if (!features) return;
            const collect = collectRef.current;
            if (collect) {
              if (t - collect.since < SETTLE_MS) return;
              collect.frames.push(features);
              if (collect.frames.length < FRAMES_PER_POINT) return;
              // Median frame per point, like the lab: blinks don't teach.
              const median = features.map((_, i) => {
                const values = collect.frames.map((frame) => frame[i]).sort((a, b) => a - b);
                return values[Math.floor(values.length / 2)];
              });
              const points = collect.phase === "calibrating" ? CALIBRATION_POINTS : VALIDATION_POINTS;
              const [fx, fy] = points[collect.index];
              const sample = {
                features: median,
                x: fx * window.innerWidth,
                y: fy * window.innerHeight,
              };
              (collect.phase === "calibrating" ? collect.training : collect.validation).push(sample);
              collect.frames = [];
              collect.index++;
              collect.since = t;
              if (collect.index >= points.length) {
                if (collect.phase === "calibrating") {
                  collect.phase = "validating";
                  collect.index = 0;
                } else {
                  finishCalibration();
                  return;
                }
              }
              const nextPoints = collect.phase === "calibrating" ? CALIBRATION_POINTS : VALIDATION_POINTS;
              const [nfx, nfy] = nextPoints[collect.index];
              setCalibration({
                phase: collect.phase,
                x: nfx * window.innerWidth,
                y: nfy * window.innerHeight,
                index: collect.index + (collect.phase === "validating" ? CALIBRATION_POINTS.length : 0),
                total: CALIBRATION_POINTS.length + VALIDATION_POINTS.length,
              });
              return;
            }
            const stored = storedRef.current;
            if (!stored) return;
            const predicted = predictGaze(stored.calibration, features);
            if (!predicted) return;
            eyeRef.current = { ...predicted, t };
            emit(t);
          },
          (error) => callbacks.current.onNotice?.(error.message),
        );
        if (closed) {
          tracker.close();
          return;
        }
        await tracker.start(video);
        if (!closed) setCameraOn(true);
      } catch (error) {
        if (!closed) {
          callbacks.current.onNotice?.(
            error instanceof Error ? error.message : "Não consegui abrir a câmera para o olhar.",
          );
        }
      }
    })();

    return () => {
      closed = true;
      setCameraOn(false);
      eyeRef.current = null;
      featuresRef.current = null;
      tracker?.close();
    };
  }, [mode, visible, emit, finishCalibration]);

  /** The current gaze as a backend observation, when fresh enough to send. */
  const attention = useCallback((): VisualAttention | null => {
    const latest = latestRef.current;
    if (!latest || mode === "off") return null;
    if (performance.now() - latest.t > 10_000) return null;
    return {
      source:
        latest.source === "mouse"
          ? "mouse-dwell"
          : latest.source === "fusion"
            ? "gaze-mouse-fusion"
            : "webcam-calibrated",
      coordinate_space: "viewport-css-pixels",
      x: Math.max(0, Math.min(window.innerWidth - 1, latest.x)),
      y: Math.max(0, Math.min(window.innerHeight - 1, latest.y)),
      viewport_width: window.innerWidth,
      viewport_height: window.innerHeight,
      captured_at_ms: Date.now(),
      calibration_error_px: storedRef.current?.errorPx ?? 0,
      target: null,
    };
  }, [mode]);

  return {
    cameraOn,
    calibration,
    errorPx,
    needsCalibration,
    startCalibration,
    cancelCalibration,
    attention,
  };
}
