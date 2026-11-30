import { Easing, interpolate } from "remotion";

// Curvas premium (do guia oficial de timing do Remotion).
export const EASE_OUT = Easing.bezier(0.16, 1, 0.3, 1); // entrada crisp, sem overshoot
export const EASE_INOUT = Easing.bezier(0.45, 0, 0.55, 1); // editorial
export const POP = Easing.bezier(0.34, 1.45, 0.64, 1); // leve overshoot, p/ ênfase

/** Progresso 0..1 com easing, clampado. */
export const prog = (
  frame: number,
  from: number,
  dur: number,
  easing: (n: number) => number = EASE_OUT,
): number =>
  interpolate(frame, [from, from + Math.max(1, dur)], [0, 1], {
    easing,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

/** Fade de saída nos últimos `dur` frames. */
export const outro = (frame: number, total: number, dur: number): number =>
  interpolate(frame, [total - dur, total], [1, 0], {
    easing: EASE_INOUT,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

export const fmt = (n: number, decimals = 0): string =>
  n.toLocaleString("pt-BR", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
