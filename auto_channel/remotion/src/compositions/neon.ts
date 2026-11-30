import { Easing } from "remotion";

// ─────────────────────────────────────────────────────────────────────────────
// NEON DESIGN SYSTEM
// Extracted from the APPROVED CompareOverlay redesign (electric cyan + magenta,
// near-black panel, layered glow/bloom, glowing Sora numbers, vertical columns).
// This is the single source of truth so every overlay matches it exactly.
// Pure module — no side effects.
// ─────────────────────────────────────────────────────────────────────────────

// ─── PALETTE (hex) ───────────────────────────────────────────────────────────
export const NEON_CYAN    = "#00E5FF";
export const NEON_MAGENTA = "#FF2EC4";
export const NEON_VIOLET  = "#B14CFF";
export const NEON_LIME    = "#39FF14";
export const NEON_AMBER   = "#FF9900";

// Ordered palette used to color successive series/items.
export const NEON_PALETTE = [
  NEON_CYAN,
  NEON_MAGENTA,
  NEON_VIOLET,
  NEON_LIME,
  NEON_AMBER,
] as const;

// ─── PALETTE (rgb triplets, for building rgba() at runtime) ──────────────────
export const CYAN_RGB    = "0,229,255";
export const MAGENTA_RGB = "255,46,196";
export const VIOLET_RGB  = "177,76,255";
export const LIME_RGB    = "57,255,20";
export const AMBER_RGB   = "255,153,0";

// rgba() prefixes (close the paren + alpha at call site, e.g. `${CYAN_GLOW}0.12)`).
export const CYAN_GLOW    = "rgba(0,229,255,";
export const MAGENTA_GLOW = "rgba(255,46,196,";

// ─── SURFACE / TRACK / TEXT ──────────────────────────────────────────────────
export const BG_PANEL     = "rgba(8,6,18,0.92)";      // near-black frosted panel
export const GRID_LINE    = "rgba(0,229,255,0.07)";   // faint cyan grid lines
export const TRACK_DIM    = "rgba(0,229,255,0.055)";  // empty bar track fill
export const TRACK_BORDER = "rgba(0,229,255,0.22)";   // track / panel border
export const TEXT_BRIGHT  = "#EEF4FF";                 // primary glowing title text
export const TEXT_DIM     = "#C4D4EE";                 // secondary label text

// Convenience aliases matching the task's requested naming.
export const bgPanel  = BG_PANEL;
export const trackDim = TRACK_DIM;
export const textDim  = TEXT_DIM;

// ─── COLOR HELPERS ───────────────────────────────────────────────────────────
const HEX_TO_RGB: Record<string, string> = {
  [NEON_CYAN]:    CYAN_RGB,
  [NEON_MAGENTA]: MAGENTA_RGB,
  [NEON_VIOLET]:  VIOLET_RGB,
  [NEON_LIME]:    LIME_RGB,
  [NEON_AMBER]:   AMBER_RGB,
};

/** Returns the "r,g,b" triplet for a known neon hex, else white. */
export function rgb(hex: string): string {
  return HEX_TO_RGB[hex] ?? "255,255,255";
}

/** Builds an rgba() string from a known neon hex + alpha. */
export const glow = (hex: string, a: number): string => `rgba(${rgb(hex)},${a})`;

// ─── GLOW BUILDERS ───────────────────────────────────────────────────────────
// The bars use a 3-layer bloom box-shadow (+ inner top highlight), where the
// blur radii scale with how "lit" the bar is. `intensity` (0..1) reproduces the
// `ambientGlow` factor used in CompareOverlay (0 = resting, 1 = fully bloomed).

/**
 * 3-layer neon bloom box-shadow used on the rising bars.
 * @param colorRgb a "r,g,b" triplet (e.g. CYAN_RGB or rgb(hex))
 * @param intensity 0..1 bloom amount (default 1 = fully bloomed)
 * @param withInnerHighlight append the inset top sheen used on filled bars
 */
export function neonGlowShadow(
  colorRgb: string,
  intensity: number = 1,
  withInnerHighlight: boolean = true,
): string {
  const layers = [
    `0 0 ${14 + intensity * 18}px rgba(${colorRgb},0.75)`,
    `0 0 ${28 + intensity * 28}px rgba(${colorRgb},0.45)`,
    `0 0 ${54 + intensity * 40}px rgba(${colorRgb},0.22)`,
  ];
  if (withInnerHighlight) layers.push(`inset 0 1px 0 rgba(255,255,255,0.35)`);
  return layers.join(", ");
}

/**
 * 3-layer neon text-shadow for glowing numbers / titles.
 * @param colorRgb a "r,g,b" triplet (e.g. rgb(color))
 * @param intensity 0..1 bloom amount (default 1)
 */
export function neonTextGlow(colorRgb: string, intensity: number = 1): string {
  return [
    `0 0 ${8 + intensity * 20}px rgba(${colorRgb},0.95)`,
    `0 0 ${20 + intensity * 28}px rgba(${colorRgb},0.6)`,
    `0 0 ${42 + intensity * 40}px rgba(${colorRgb},0.28)`,
    `0 2px 8px rgba(0,0,0,0.8)`,
  ].join(", ");
}

// ─── EASING ──────────────────────────────────────────────────────────────────
// CRISP: snappy ease-out, no overshoot (entrances, reveals).
export const CRISP = Easing.bezier(0.16, 1, 0.3, 1);
// OVERSHOOT: pop-in with slight overshoot (numbers / emphasis).
export const OVERSHOOT = Easing.bezier(0.34, 1.45, 0.64, 1);
// PREMIUM: editorial ease-in-out (transitions / fades).
export const PREMIUM = Easing.bezier(0.45, 0, 0.55, 1);
