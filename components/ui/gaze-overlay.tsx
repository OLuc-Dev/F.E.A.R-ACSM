"use client";

import { Crosshair, Eye, X } from "lucide-react";

import type { CalibrationState, GazeMode } from "@/lib/use-gaze";
import { GAZE_MODE_LABEL } from "@/lib/use-gaze";
import type { ProactiveMode } from "@/lib/gaze";
import { PROACTIVE_LABEL } from "@/lib/gaze";

/**
 * The gaze indicator: always visible while gaze tracking is on, with the
 * camera state, the proactive mode, and a kill switch. Webcam frames never
 * leave the page; this chip is how the person knows the camera is open.
 */
export function GazeIndicator({
  mode,
  cameraOn,
  errorPx,
  needsCalibration,
  proactive,
  onCycleProactive,
  onCalibrate,
  onTurnOff,
}: {
  mode: GazeMode;
  cameraOn: boolean;
  errorPx: number | null;
  needsCalibration: boolean;
  proactive: ProactiveMode;
  onCycleProactive: () => void;
  onCalibrate: () => void;
  onTurnOff: () => void;
}) {
  if (mode === "off") return null;
  return (
    <div className="fixed left-1/2 top-4 z-50 flex -translate-x-1/2 items-center gap-2 rounded-full border border-overlay/10 bg-card/70 px-3 py-1.5 text-xs text-muted-foreground backdrop-blur-xl">
      <span
        className={`size-2 rounded-full ${cameraOn ? "bg-rose-400 shadow-[0_0_8px_2px_rgba(251,113,133,0.5)]" : "bg-cyan-300"}`}
        aria-hidden
      />
      <span>
        Olhar: {GAZE_MODE_LABEL[mode]}
        {mode === "eye" && cameraOn ? " · câmera aberta (só coordenadas saem daqui)" : ""}
        {mode === "eye" && errorPx !== null ? ` · erro ~${errorPx}px` : ""}
      </span>
      {mode === "eye" && needsCalibration ? (
        <button onClick={onCalibrate} className="tap font-medium text-brand hover:underline">
          calibrar
        </button>
      ) : mode === "eye" ? (
        <button onClick={onCalibrate} className="tap hover:text-foreground hover:underline">
          recalibrar
        </button>
      ) : null}
      <button
        onClick={onCycleProactive}
        className="tap hover:text-foreground hover:underline"
        title="Como ele comenta o que você está olhando"
      >
        comentários: {PROACTIVE_LABEL[proactive]}
      </button>
      <button
        onClick={onTurnOff}
        aria-label="Desligar o olhar"
        className="tap grid size-5 place-items-center rounded-full hover:bg-overlay/10 hover:text-foreground"
      >
        <X className="size-3.5" />
      </button>
    </div>
  );
}

/** Full-screen calibration: look at each dot until it moves. */
export function GazeCalibration({ state, onCancel }: { state: CalibrationState; onCancel: () => void }) {
  return (
    <div
      className="fixed inset-0 z-[70] bg-black/70 backdrop-blur-sm"
      role="dialog"
      aria-label="Calibração do olhar"
    >
      <div className="absolute left-1/2 top-8 w-full max-w-md -translate-x-1/2 px-4 text-center">
        <p className="flex items-center justify-center gap-2 text-sm font-medium text-foreground">
          <Eye className="size-4 text-brand" />
          {state.phase === "calibrating" ? "Calibrando o olhar" : "Conferindo a calibração"}
        </p>
        <p className="mt-1 text-xs leading-5 text-muted-foreground">
          Olhe para o ponto e mantenha a cabeça parada. Ponto {state.index + 1} de {state.total}. Nada de
          vídeo sai desta página.
        </p>
        <button
          onClick={onCancel}
          className="tap mt-3 rounded-full border border-overlay/15 px-3 py-1 text-xs text-muted-foreground hover:text-foreground"
        >
          cancelar
        </button>
      </div>
      <div
        className="absolute -translate-x-1/2 -translate-y-1/2"
        style={{ left: state.x, top: state.y }}
        aria-hidden
      >
        <span className="relative grid size-10 place-items-center">
          <span className="absolute inset-0 animate-ping rounded-full bg-brand/30" />
          <Crosshair className="size-8 text-brand" />
        </span>
      </div>
    </div>
  );
}
