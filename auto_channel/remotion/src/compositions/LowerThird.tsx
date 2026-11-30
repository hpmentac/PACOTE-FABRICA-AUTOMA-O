import React from "react";
import {
  AbsoluteFill,
  useCurrentFrame,
  useVideoConfig,
  interpolate,
  spring,
} from "remotion";
import { mergeTheme, Theme } from "../theme";
import { prog, outro } from "../anim";
import {
  NEON_CYAN,
  NEON_MAGENTA,
  CYAN_GLOW,
  MAGENTA_GLOW,
  CYAN_RGB,
  BG_PANEL,
  TRACK_BORDER,
  TEXT_BRIGHT,
  TEXT_DIM,
  glow,
  neonTextGlow,
  CRISP,
} from "./neon";

// OVERLAY: transparent background — ProRes 4444 alpha composited over footage.
// Lower-third / TERM highlight: big glowing title + subtitle, neon accent bar.
// Anchored LOWER-LEFT (top:600) so the caption zone (bottom ~22%) stays free.
// Premium: spring card entrance + choreographed accent → kicker → title → subtitle stagger.
export type LowerThirdProps = {
  title: string;
  subtitle?: string;
  kicker?: string;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const lowerThirdDefaults: LowerThirdProps = {
  title: "Freio-motor",
  subtitle: "usa a compressão do motor para frear",
  kicker: "Conceito",
  durationInSeconds: 4,
  theme: {},
};

// Neon palette, glow builders and easings come from ./neon (shared design system).

export const LowerThird: React.FC<LowerThirdProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const out = outro(frame, durationInFrames, Math.round(fps * 0.4));

  // ── Card entrance: premium spring from left ──
  const cardSpring = spring({
    frame,
    fps,
    config: { damping: 28, stiffness: 220, mass: 0.8 },
    durationInFrames: Math.round(fps * 0.7),
  });
  const tx = (1 - cardSpring) * -70;
  const cardOpacity = cardSpring * out;

  // ── Internal stagger: accent bar → kicker → title → subtitle ──
  const accentP = prog(frame, Math.round(fps * 0.02), Math.round(fps * 0.4), CRISP);
  const kickerP = prog(frame, Math.round(fps * 0.06), Math.round(fps * 0.32), CRISP);
  const titleP = prog(frame, Math.round(fps * 0.18), Math.round(fps * 0.42), CRISP);
  const subP = prog(frame, Math.round(fps * 0.35), Math.round(fps * 0.38), CRISP);

  // Accent bar "grows" from the top down as it reveals.
  const accentScaleY = accentP;

  // Title settles to full bloom; small breathing of glow as it locks in.
  const titleGlow = interpolate(titleP, [0, 1], [0.35, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ backgroundColor: "transparent" }}>
      <div
        style={{
          position: "absolute",
          left: 96,
          top: 600,
          maxWidth: 1140,
          opacity: cardOpacity,
          transform: `translateX(${tx}px)`,
          display: "flex",
          alignItems: "stretch",
          gap: 0,
        }}
      >
        {/* ── Neon accent side-bar (cyan→magenta) with layered bloom ── */}
        <div
          style={{
            position: "relative",
            width: 8,
            flexShrink: 0,
            borderRadius: "5px 0 0 5px",
            transformOrigin: "top center",
            transform: `scaleY(${accentScaleY})`,
            background: `linear-gradient(180deg, ${NEON_CYAN} 0%, ${NEON_MAGENTA} 100%)`,
            boxShadow: [
              `0 0 10px ${CYAN_GLOW}0.9)`,
              `0 0 26px ${CYAN_GLOW}0.55)`,
              `0 0 52px ${MAGENTA_GLOW}0.4)`,
              `inset 0 1px 0 rgba(255,255,255,0.5)`,
            ].join(", "),
          }}
        >
          {/* Bright leading cap glow at the bar head */}
          <div
            style={{
              position: "absolute",
              top: -6,
              left: -10,
              right: -10,
              height: 24,
              borderRadius: "50%",
              background: `radial-gradient(ellipse at center, ${CYAN_GLOW}0.95), transparent 70%)`,
              filter: "blur(5px)",
              opacity: accentP,
              pointerEvents: "none",
            }}
          />
        </div>

        {/* ── Card body: near-black frosted panel ── */}
        <div
          style={{
            position: "relative",
            background: BG_PANEL,
            border: `1px solid ${TRACK_BORDER}`,
            borderLeft: "none",
            borderRadius: "0 22px 22px 0",
            padding: "26px 52px 30px 36px",
            overflow: "hidden",
            boxShadow: [
              `0 0 0 1px ${CYAN_GLOW}0.05)`,
              `0 0 50px ${CYAN_GLOW}0.14)`,
              `0 28px 90px rgba(0,0,0,0.72)`,
              `inset 0 1px 0 ${CYAN_GLOW}0.14)`,
            ].join(", "),
          }}
        >
          {/* Corner ambient glows (cyan top-left, magenta bottom-right) */}
          <div
            style={{
              position: "absolute",
              top: -60,
              left: -40,
              width: 260,
              height: 260,
              background: `radial-gradient(circle, ${CYAN_GLOW}0.12) 0%, transparent 70%)`,
              pointerEvents: "none",
              borderRadius: "50%",
            }}
          />
          <div
            style={{
              position: "absolute",
              bottom: -70,
              right: -50,
              width: 280,
              height: 280,
              background: `radial-gradient(circle, ${MAGENTA_GLOW}0.10) 0%, transparent 70%)`,
              pointerEvents: "none",
              borderRadius: "50%",
            }}
          />

          {/* Faint scanline / sheen across the top edge */}
          <div
            style={{
              position: "absolute",
              top: 0,
              left: 0,
              right: 0,
              height: 2,
              background: `linear-gradient(90deg, transparent, ${CYAN_GLOW}0.55) 18%, ${MAGENTA_GLOW}0.45) 82%, transparent)`,
              boxShadow: `0 0 10px ${CYAN_GLOW}0.4)`,
              pointerEvents: "none",
            }}
          />

          {/* ── Kicker ── */}
          <div
            style={{
              position: "relative",
              opacity: kickerP,
              transform: `translateY(${(1 - kickerP) * -8}px)`,
              marginBottom: 8,
              display: "flex",
              alignItems: "center",
              gap: 12,
            }}
          >
            {/* small neon tick before the kicker */}
            <div
              style={{
                width: 22,
                height: 3,
                borderRadius: 2,
                background: `linear-gradient(90deg, ${NEON_CYAN}, ${NEON_MAGENTA})`,
                boxShadow: `0 0 8px ${CYAN_GLOW}0.85), 0 0 16px ${CYAN_GLOW}0.4)`,
                flexShrink: 0,
              }}
            />
            <span
              style={{
                fontFamily: t.fontBody,
                fontWeight: 700,
                fontSize: 20,
                letterSpacing: 5,
                textTransform: "uppercase",
                color: NEON_CYAN,
                textShadow: `0 0 16px ${CYAN_GLOW}0.6), 0 0 32px ${CYAN_GLOW}0.3)`,
              }}
            >
              {props.kicker ?? "Conceito"}
            </span>
          </div>

          {/* ── Title: big glowing Sora ── */}
          <div
            style={{
              position: "relative",
              opacity: titleP,
              transform: `translateY(${(1 - titleP) * 14}px)`,
            }}
          >
            <div
              style={{
                fontFamily: t.fontDisplay,
                fontWeight: 800,
                fontSize: 76,
                letterSpacing: -2,
                color: TEXT_BRIGHT,
                lineHeight: 1.0,
                textShadow: neonTextGlow(CYAN_RGB, titleGlow),
              }}
            >
              {props.title}
            </div>
          </div>

          {/* ── Subtitle ── */}
          {props.subtitle ? (
            <div
              style={{
                position: "relative",
                fontFamily: t.fontBody,
                fontWeight: 500,
                fontSize: 34,
                color: TEXT_DIM,
                marginTop: 12,
                opacity: subP,
                transform: `translateY(${(1 - subP) * 8}px)`,
                letterSpacing: -0.1,
                textShadow: `0 0 18px ${MAGENTA_GLOW}0.18), 0 2px 12px rgba(0,0,0,0.85)`,
              }}
            >
              {props.subtitle}
            </div>
          ) : null}

          {/* ── Luminous baseline under the block ── */}
          <div
            style={{
              position: "relative",
              marginTop: 16,
              height: 2,
              width: "100%",
              opacity: subP,
              background: `linear-gradient(90deg, ${glow(NEON_CYAN, 0.9)} 0%, ${glow(NEON_MAGENTA, 0.7)} 60%, transparent 100%)`,
              boxShadow: [
                `0 0 6px ${CYAN_GLOW}0.7)`,
                `0 0 18px ${MAGENTA_GLOW}0.4)`,
              ].join(", "),
              transformOrigin: "left center",
              transform: `scaleX(${subP})`,
            }}
          />
        </div>
      </div>
    </AbsoluteFill>
  );
};
