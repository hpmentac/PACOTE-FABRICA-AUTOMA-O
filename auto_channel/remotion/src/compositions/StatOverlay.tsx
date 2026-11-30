import React from "react";
import {
  AbsoluteFill,
  useCurrentFrame,
  useVideoConfig,
  interpolate,
  spring,
  Easing,
} from "remotion";
import { mergeTheme, Theme } from "../theme";
import { outro, fmt, prog } from "../anim";
import {
  NEON_CYAN,
  NEON_MAGENTA,
  CYAN_GLOW,
  MAGENTA_GLOW,
  BG_PANEL,
  TRACK_DIM,
  TRACK_BORDER,
  TEXT_BRIGHT,
  TEXT_DIM,
  glow,
  rgb,
  neonGlowShadow,
  neonTextGlow,
  CRISP,
  OVERSHOOT,
} from "./neon";

// OVERLAY: transparent background — ProRes 4444 alpha composited over footage.
// riseInSeconds: duration (seconds) for the number to count 0 → value (synced to narration).
export type StatOverlayProps = {
  value: number;
  unit?: string;
  label?: string;
  kicker?: string;
  decimals?: number;
  prefix?: string;
  riseInSeconds?: number;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const statOverlayDefaults: StatOverlayProps = {
  value: 38,
  unit: "toneladas",
  label: "na caçamba",
  kicker: "Em números",
  decimals: 0,
  prefix: "",
  riseInSeconds: 1.5,
  durationInSeconds: 4,
  theme: {},
};

// Crisp entrance + pop-in emphasis come from the shared neon design system.
const CRISP_EASE = CRISP;
const POP_IN = OVERSHOOT;

// The big number glows cyan by default; the unit/accents pick up magenta as the
// secondary neon. We resolve the accent from the theme but fall back to the
// approved neon palette so the look stays consistent.
export const StatOverlay: React.FC<StatOverlayProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  // Primary neon = number color. Honor an explicit theme accent if it looks neon,
  // else default to electric cyan. Secondary accent = magenta.
  const accent = (props.theme && props.theme.accent) ? (props.theme.accent as string) : NEON_CYAN;
  const accent2 = (props.theme && props.theme.accent2) ? (props.theme.accent2 as string) : NEON_MAGENTA;
  const accentRgb = rgb(accent);
  const accent2Rgb = rgb(accent2);

  // ── Card entrance: spring from left + rise, premium physics ──
  const cardSpring = spring({
    frame,
    fps,
    config: { damping: 26, stiffness: 200, mass: 0.85 },
    durationInFrames: fps,
  });
  const out = outro(frame, durationInFrames, Math.round(fps * 0.4));
  const tx = (1 - cardSpring) * -70;
  const ty = (1 - cardSpring) * 40;
  const cardOpacity = cardSpring * out;

  // ── Choreographed internal stagger (Premium: kicker → number → label → bar) ──
  const kickerP = prog(frame, 0, Math.round(fps * 0.35), CRISP_EASE);
  const numberDelay = Math.round(fps * 0.08);
  // Number pop (scale-in emphasis) — separate from count-up value.
  const numberPop = prog(frame, numberDelay, Math.round(fps * 0.45), POP_IN);
  const labelDelay = numberDelay + Math.round(fps * 0.16);
  const labelP = prog(frame, labelDelay, Math.round(fps * 0.35), CRISP_EASE);
  const barDelay = labelDelay + Math.round(fps * 0.08);
  const barP = prog(frame, barDelay, Math.round(fps * 0.25), CRISP_EASE);

  // ── Rise: number counts from 0 → value over riseInSeconds ──
  const rise = (props.riseInSeconds ?? 1.5) * fps;
  const riseProgress = interpolate(
    frame,
    [numberDelay, numberDelay + rise],
    [0, 1],
    {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: Easing.out(Easing.cubic),
    },
  );
  const countValue = (props.value ?? 0) * riseProgress;
  const barWidth = riseProgress * 100;

  // Glow intensity blooms as the number counts up, peaking when it lands.
  const numGlow = 0.35 + riseProgress * 0.65; // 0.35 → 1.0
  // Idle shimmer so the panel never looks static even after the count lands.
  const shimmer = 0.5 + 0.5 * Math.sin((frame / fps) * 2.4);
  const restGlow = Math.max(numGlow, 0.82 + shimmer * 0.18);

  return (
    <AbsoluteFill style={{ backgroundColor: "transparent" }}>
      <div
        style={{
          position: "absolute",
          left: 92,
          top: 240,
          opacity: cardOpacity,
          transform: `translate(${tx}px, ${ty}px)`,
        }}
      >
        <div
          style={{
            position: "relative",
            background: BG_PANEL,
            border: `1px solid ${TRACK_BORDER}`,
            borderRadius: 26,
            padding: "46px 70px 50px 64px",
            minWidth: 500,
            // Layered neon bloom around the near-black panel + deep drop shadow.
            boxShadow: [
              `0 0 0 1px ${CYAN_GLOW}0.06)`,
              `0 0 60px ${CYAN_GLOW}0.14)`,
              `0 0 120px ${MAGENTA_GLOW}0.06)`,
              `0 34px 110px rgba(0,0,0,0.74)`,
              `inset 0 1px 0 ${CYAN_GLOW}0.16)`,
            ].join(", "),
            overflow: "visible",
          }}
        >
          {/* Glowing left edge bar (cyan→magenta) */}
          <div
            style={{
              position: "absolute",
              left: 0,
              top: 22,
              bottom: 22,
              width: 5,
              borderRadius: 4,
              background: `linear-gradient(180deg, ${accent}, ${accent2})`,
              boxShadow: [
                `0 0 10px ${glow(accent, 0.9)}`,
                `0 0 26px ${glow(accent, 0.5)}`,
                `0 0 54px ${glow(accent2, 0.3)}`,
              ].join(", "),
            }}
          />

          {/* Corner ambient glows */}
          <div
            style={{
              position: "absolute",
              top: -50,
              left: -50,
              width: 240,
              height: 240,
              background: `radial-gradient(circle, ${CYAN_GLOW}0.12) 0%, transparent 70%)`,
              pointerEvents: "none",
              borderRadius: "50%",
            }}
          />
          <div
            style={{
              position: "absolute",
              bottom: -50,
              right: -50,
              width: 220,
              height: 220,
              background: `radial-gradient(circle, ${MAGENTA_GLOW}0.10) 0%, transparent 70%)`,
              pointerEvents: "none",
              borderRadius: "50%",
            }}
          />

          {/* ── Kicker / Eyebrow ── */}
          {props.kicker ? (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 14,
                marginBottom: 18,
                opacity: kickerP,
                transform: `translateY(${(1 - kickerP) * -12}px)`,
              }}
            >
              <div
                style={{
                  width: 40,
                  height: 4,
                  borderRadius: 2,
                  background: `linear-gradient(90deg, ${accent}, ${accent2})`,
                  boxShadow: `0 0 12px ${glow(accent, 0.85)}, 0 0 28px ${glow(accent, 0.45)}`,
                }}
              />
              <span
                style={{
                  fontFamily: t.fontBody,
                  fontWeight: 700,
                  fontSize: 21,
                  letterSpacing: 6,
                  textTransform: "uppercase",
                  color: `${accent}DD`,
                  textShadow: `0 0 16px ${glow(accent, 0.4)}`,
                }}
              >
                {props.kicker}
              </span>
            </div>
          ) : null}

          {/* ── Big counting number + unit ── */}
          <div
            style={{
              display: "flex",
              alignItems: "baseline",
              gap: 20,
              marginBottom: 10,
            }}
          >
            <span
              style={{
                fontFamily: t.fontDisplay,
                fontWeight: 800,
                fontSize: 170,
                lineHeight: 0.88,
                letterSpacing: -6,
                color: TEXT_BRIGHT,
                // Massive layered neon bloom; intensity tracks the count-up.
                textShadow: neonTextGlow(accentRgb, restGlow),
                transform: `translateY(${(1 - numberPop) * 26}px) scale(${0.82 + numberPop * 0.18})`,
                transformOrigin: "left bottom",
                display: "block",
              }}
            >
              {props.prefix ?? ""}
              {fmt(countValue, props.decimals ?? 0)}
            </span>
            {props.unit ? (
              <span
                style={{
                  fontFamily: t.fontDisplay,
                  fontWeight: 700,
                  fontSize: 54,
                  color: accent2,
                  letterSpacing: -0.5,
                  opacity: labelP,
                  textShadow: neonTextGlow(accent2Rgb, 0.5 + riseProgress * 0.5),
                }}
              >
                {props.unit}
              </span>
            ) : null}
          </div>

          {/* ── Label ── */}
          {props.label ? (
            <div
              style={{
                fontFamily: t.fontBody,
                fontWeight: 600,
                fontSize: 32,
                color: TEXT_DIM,
                opacity: labelP,
                marginBottom: 26,
                transform: `translateY(${(1 - labelP) * 10}px)`,
                letterSpacing: -0.2,
                textShadow: `0 2px 12px rgba(0,0,0,0.8)`,
              }}
            >
              {props.label}
            </div>
          ) : null}

          {/* ── Progress bar — synced to count-up (rises in lockstep) ── */}
          <div
            style={{
              position: "relative",
              height: 9,
              borderRadius: 8,
              background: TRACK_DIM,
              border: `1px solid ${TRACK_BORDER}`,
              overflow: "hidden",
              marginTop: props.label ? 0 : 22,
              opacity: barP,
            }}
          >
            <div
              style={{
                position: "absolute",
                top: 0,
                bottom: 0,
                left: 0,
                width: `${barWidth}%`,
                borderRadius: 8,
                background: `linear-gradient(90deg, ${glow(accent, 0.95)} 0%, ${glow(accent2, 0.95)} 100%)`,
                boxShadow: neonGlowShadow(accentRgb, 0.6 + riseProgress * 0.4, false),
              }}
            >
              {/* Top sheen on the bar */}
              <div
                style={{
                  position: "absolute",
                  inset: 0,
                  borderRadius: 8,
                  background:
                    "linear-gradient(180deg, rgba(255,255,255,0.45) 0%, transparent 100%)",
                  pointerEvents: "none",
                }}
              />
            </div>
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};
