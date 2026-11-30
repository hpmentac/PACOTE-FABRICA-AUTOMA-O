import React from "react";
import {
  AbsoluteFill,
  useCurrentFrame,
  useVideoConfig,
  interpolate,
  spring,
} from "remotion";
import { mergeTheme, Theme } from "../theme";
import { outro, fmt, prog } from "../anim";
import {
  NEON_CYAN,
  NEON_MAGENTA,
  NEON_PALETTE,
  CYAN_GLOW,
  MAGENTA_GLOW,
  BG_PANEL,
  GRID_LINE,
  TRACK_DIM,
  TRACK_BORDER,
  glow,
  rgb,
  neonGlowShadow,
  neonTextGlow,
  CRISP,
  OVERSHOOT,
} from "./neon";

// OVERLAY: transparent background — ProRes 4444 alpha composited over footage.
// items[i].revealMs = ms from overlay start when that bar begins rising.
// FALLBACK: if no revealMs, uses stagger (i * 400ms).
export type CompareItem = {
  label: string;
  value: number;
  color?: string;
  revealMs?: number;
};

export type CompareOverlayProps = {
  title?: string;
  kicker?: string;
  unit?: string;
  items: CompareItem[];
  decimals?: number;
  riseInSeconds?: number;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const compareOverlayDefaults: CompareOverlayProps = {
  title: "Custo de pernoite/mês",
  kicker: "Comparação",
  unit: "R$",
  items: [
    { label: "Hotel rodoviário", value: 3600 },
    { label: "Cabine do caminhão", value: 0 },
  ],
  decimals: 0,
  riseInSeconds: 1.5,
  durationInSeconds: 5,
  theme: {},
};

// Neon palette, color helpers, glow builders and easings come from ./neon
// (shared design system extracted from this approved CompareOverlay).
const POP_IN = OVERSHOOT;
const TRACK_BG = TRACK_DIM;

const FALLBACK_STAGGER_MS = 400;

// ─── LAYOUT CONSTANTS ────────────────────────────────────────────────────────
const BAR_MAX_H = 260;  // max bar height in px
const LABEL_H   = 52;   // label zone height
const NUM_ZONE  = 60;   // reserved space above bar track for the value number
// Total column height = NUM_ZONE + BAR_MAX_H + LABEL_H

// ─── GRID LINES ──────────────────────────────────────────────────────────────
const GridLines: React.FC<{ count?: number }> = ({ count = 4 }) => (
  <div
    style={{
      position: "absolute",
      inset: 0,
      display: "flex",
      flexDirection: "column",
      justifyContent: "space-between",
      pointerEvents: "none",
    }}
  >
    {Array.from({ length: count + 1 }).map((_, i) => (
      <div
        key={i}
        style={{
          width: "100%",
          height: i === count ? 2 : 1,
          background: i === count
            ? `linear-gradient(90deg, transparent, ${NEON_CYAN}55 25%, ${NEON_CYAN}55 75%, transparent)`
            : GRID_LINE,
          boxShadow: i === count
            ? `0 0 8px ${NEON_CYAN}44, 0 0 20px ${NEON_CYAN}22`
            : "none",
          flexShrink: 0,
        }}
      />
    ))}
  </div>
);

// ─── MAIN COMPONENT ──────────────────────────────────────────────────────────
export const CompareOverlay: React.FC<CompareOverlayProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const items = props.items ?? [];
  const max = Math.max(...items.map((i) => i.value), 1);
  const out = outro(frame, durationInFrames, Math.round(fps * 0.4));

  // ── Container entrance ──────────────────────────────────────────────────
  const containerSpring = spring({
    frame,
    fps,
    config: { damping: 28, stiffness: 220, mass: 0.8 },
    durationInFrames: fps,
  });
  const containerTY = (1 - containerSpring) * 60;
  const containerOpacity = containerSpring * out;

  // ── Header ──────────────────────────────────────────────────────────────
  const titleP = prog(frame, Math.round(fps * 0.08), Math.round(fps * 0.4), CRISP);
  const unitP  = prog(frame, Math.round(fps * 0.15), Math.round(fps * 0.35), CRISP);

  const barRiseDur = Math.min(
    Math.round((props.riseInSeconds ?? 1.2) * fps),
    Math.round(fps * 0.9),
  );

  const n = items.length;
  const COL_W   = n <= 2 ? 190 : n <= 3 ? 165 : 135;
  const COL_GAP = n <= 2 ? 44  : n <= 3 ? 32  : 24;
  const PAD_H   = 40;
  const PAD_V   = 36;

  const colTotalH = NUM_ZONE + BAR_MAX_H + LABEL_H;

  return (
    <AbsoluteFill style={{ backgroundColor: "transparent" }}>
      <div
        style={{
          position: "absolute",
          right: 72,
          top: 90,
          opacity: containerOpacity,
          transform: `translateY(${containerTY}px)`,
        }}
      >
        <div
          style={{
            background: BG_PANEL,
            borderRadius: 20,
            border: `1px solid ${TRACK_BORDER}`,
            boxShadow: [
              `0 0 0 1px ${CYAN_GLOW}0.05)`,
              `0 0 50px ${CYAN_GLOW}0.12)`,
              `0 28px 90px rgba(0,0,0,0.72)`,
              `inset 0 1px 0 ${CYAN_GLOW}0.14)`,
            ].join(", "),
            padding: `${PAD_V}px ${PAD_H}px ${PAD_V + 4}px`,
            position: "relative",
          }}
        >
          {/* Corner ambient glows */}
          <div style={{
            position: "absolute", top: -40, left: -40, width: 220, height: 220,
            background: `radial-gradient(circle, ${CYAN_GLOW}0.10) 0%, transparent 70%)`,
            pointerEvents: "none", borderRadius: "50%",
          }} />
          <div style={{
            position: "absolute", bottom: -40, right: -40, width: 200, height: 200,
            background: `radial-gradient(circle, ${MAGENTA_GLOW}0.08) 0%, transparent 70%)`,
            pointerEvents: "none", borderRadius: "50%",
          }} />

          {/* ── Title ── */}
          {props.title ? (
            <div
              style={{
                marginBottom: 20,
                opacity: titleP,
                transform: `translateY(${(1 - titleP) * 12}px)`,
                display: "flex",
                alignItems: "center",
                gap: 14,
              }}
            >
              <div style={{
                width: 4, height: 30, borderRadius: 2, flexShrink: 0,
                background: `linear-gradient(180deg, ${NEON_CYAN}, ${NEON_MAGENTA})`,
                boxShadow: `0 0 8px ${NEON_CYAN}bb, 0 0 24px ${NEON_CYAN}55, 0 0 48px ${NEON_CYAN}22`,
              }} />
              <div>
                <div style={{
                  fontFamily: t.fontDisplay, fontWeight: 800,
                  fontSize: 30, letterSpacing: -0.8, lineHeight: 1.1,
                  color: "#EEF4FF",
                  textShadow: `0 0 30px ${CYAN_GLOW}0.30), 0 2px 12px rgba(0,0,0,0.6)`,
                }}>
                  {props.title}
                </div>
                {props.unit ? (
                  <div style={{
                    fontFamily: t.fontBody, fontWeight: 600, fontSize: 13,
                    letterSpacing: 4, textTransform: "uppercase" as const,
                    color: `${NEON_CYAN}99`, marginTop: 3, opacity: unitP,
                  }}>
                    {props.unit}
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          {/* ── Column chart ── */}
          {/*
            Each column is laid out as a CSS grid with 3 explicit rows:
              Row 1: NUM_ZONE   — value number (absolutely positioned within)
              Row 2: BAR_MAX_H  — track well (bar fill)
              Row 3: LABEL_H    — category label
            This forces the column to always occupy the correct height,
            regardless of whether children use position:absolute.
          */}
          <div style={{
            display: "flex",
            flexDirection: "row",
            gap: COL_GAP,
            position: "relative",
          }}>
            {/* Grid lines behind all columns */}
            <div style={{
              position: "absolute",
              left: 0, right: 0,
              top: NUM_ZONE,       // starts after number zone
              height: BAR_MAX_H,
              pointerEvents: "none",
            }}>
              <GridLines count={4} />
            </div>

            {items.map((it, idx) => {
              const color = it.color ?? NEON_PALETTE[idx % NEON_PALETTE.length];

              const fallbackMs = idx * FALLBACK_STAGGER_MS;
              const itemRevealMs = it.revealMs ?? fallbackMs;
              const revealFrame = Math.round((itemRevealMs / 1000) * fps);

              const barSpring = spring({
                frame: frame - revealFrame,
                fps,
                config: { damping: 22, stiffness: 160, mass: 0.95 },
                durationInFrames: barRiseDur,
              });

              const labelRevealFrame = Math.max(0, revealFrame - Math.round(fps * 0.08));
              const labelP = prog(frame, labelRevealFrame, Math.round(fps * 0.3), CRISP);

              const numRevealFrame = revealFrame + Math.round(barRiseDur * 0.3);
              const numP = prog(frame, numRevealFrame, Math.round(fps * 0.35), POP_IN);

              const barHeightPx = (it.value / max) * BAR_MAX_H * barSpring;
              const shown = it.value * barSpring;

              const leadingGlowOpacity = barSpring < 0.97
                ? interpolate(barSpring, [0, 0.12, 0.8, 0.97], [0, 1, 1, 0], {
                    extrapolateLeft: "clamp", extrapolateRight: "clamp",
                  })
                : 0;

              const trackOpacity = interpolate(
                frame,
                [Math.max(0, revealFrame - 3), revealFrame + 3],
                [0, 1],
                { extrapolateLeft: "clamp", extrapolateRight: "clamp" },
              );

              const ambientGlow = barSpring > 0.99 ? 1 : barSpring;

              // Number vertical position within NUM_ZONE:
              // When bar is at 0% → number sits at bottom of NUM_ZONE (numTopInZone = ~8px from bottom = NUM_ZONE - font_h)
              // When bar rises, number floats UP above the bar. But we keep it within NUM_ZONE.
              // Strategy: number always at bottom of NUM_ZONE, but opacity/scale tied to numP.
              // The "rising" effect comes from the bar itself growing below it.

              return (
                <div
                  key={idx}
                  style={{
                    width: COL_W,
                    display: "grid",
                    gridTemplateRows: `${NUM_ZONE}px ${BAR_MAX_H}px ${LABEL_H}px`,
                    flexShrink: 0,
                  }}
                >
                  {/* Row 1: Value number zone */}
                  <div style={{
                    display: "flex",
                    alignItems: "flex-end",
                    justifyContent: "center",
                    paddingBottom: 8,
                    opacity: numP,
                    transform: `scale(${0.82 + numP * 0.18})`,
                    fontFamily: t.fontDisplay,
                    fontWeight: 800,
                    fontSize: 48,
                    letterSpacing: -1.5,
                    color: color,
                    lineHeight: 1,
                    textShadow: neonTextGlow(rgb(color), ambientGlow),
                  }}>
                    {fmt(shown, props.decimals ?? 0)}
                  </div>

                  {/* Row 2: Track well + rising bar */}
                  <div style={{
                    position: "relative",
                    width: "100%",
                    height: BAR_MAX_H,
                    background: TRACK_BG,
                    border: `1px solid ${TRACK_BORDER}`,
                    borderRadius: 10,
                    overflow: "hidden",
                    opacity: trackOpacity,
                  }}>
                    {/* Filled neon bar */}
                    <div style={{
                      position: "absolute",
                      bottom: 0, left: 0, right: 0,
                      height: `${(it.value / max) * 100 * barSpring}%`,
                      borderRadius: 10,
                      background: `linear-gradient(180deg,
                        ${glow(color, 1.0)} 0%,
                        ${glow(color, 0.88)} 25%,
                        ${glow(color, 0.65)} 65%,
                        ${glow(color, 0.38)} 100%
                      )`,
                      boxShadow: neonGlowShadow(rgb(color), ambientGlow),
                    }}>
                      {/* Bright vertical core stripe */}
                      <div style={{
                        position: "absolute", top: 0, bottom: 0,
                        left: "32%", right: "32%",
                        background: `linear-gradient(180deg,
                          rgba(255,255,255,0.55) 0%,
                          rgba(255,255,255,0.14) 50%,
                          transparent 100%
                        )`,
                        borderRadius: 4, filter: "blur(3px)", pointerEvents: "none",
                      }} />
                      {/* Top highlight band */}
                      <div style={{
                        position: "absolute", top: 0, left: 0, right: 0, height: "26%",
                        background: `linear-gradient(180deg, rgba(255,255,255,0.48) 0%, rgba(255,255,255,0.0) 100%)`,
                        borderRadius: "10px 10px 0 0", pointerEvents: "none",
                      }} />
                      {/* Leading edge bloom */}
                      {barHeightPx > 4 ? (
                        <div style={{
                          position: "absolute", top: -2, left: -8, right: -8, height: 28,
                          background: `radial-gradient(ellipse at center, ${glow(color, 0.95)}, transparent 70%)`,
                          filter: "blur(8px)", opacity: leadingGlowOpacity, pointerEvents: "none",
                        }} />
                      ) : null}
                    </div>
                  </div>

                  {/* Row 3: Label + luminous baseline */}
                  <div style={{
                    display: "flex",
                    flexDirection: "column",
                    alignItems: "center",
                    paddingTop: 0,
                  }}>
                    {/* Luminous baseline */}
                    <div style={{
                      width: "110%",
                      height: 2,
                      background: `linear-gradient(90deg, transparent, ${color} 20%, ${color} 80%, transparent)`,
                      boxShadow: [
                        `0 0 6px ${glow(color, 0.85)}`,
                        `0 0 18px ${glow(color, 0.55)}`,
                        `0 0 36px ${glow(color, 0.28)}`,
                      ].join(", "),
                      opacity: trackOpacity * ambientGlow,
                      flexShrink: 0,
                    }} />
                    <div style={{
                      fontFamily: t.fontBody, fontWeight: 600, fontSize: 20,
                      color: "#C4D4EE", letterSpacing: -0.2,
                      textShadow: `0 2px 12px rgba(0,0,0,0.85)`,
                      opacity: labelP,
                      transform: `translateY(${(1 - labelP) * 8}px)`,
                      marginTop: 12,
                      textAlign: "center" as const,
                      whiteSpace: "nowrap" as const,
                    }}>
                      {it.label}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};
