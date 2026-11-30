import React from "react";
import {
  AbsoluteFill,
  useCurrentFrame,
  useVideoConfig,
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
  MAGENTA_RGB,
  GRID_LINE,
  TEXT_BRIGHT,
  TEXT_DIM,
  glow,
  neonTextGlow,
  CRISP,
  PREMIUM,
} from "./neon";

// OVERLAY: transparent background — ProRes 4444 alpha composited over footage.
// Section-title card: near-black neon scrim (footage stays visible) + centred,
// big GLOWING neon title with eyebrow/kicker + accent rule + subtitle.
// Premium choreography: kicker → title (clip reveal) → rule grows → subtitle.
// Caption-safe: content lives in the upper/centre band, clear of the bottom ~22%.
export type TitleOverlayProps = {
  title: string;
  subtitle?: string;
  kicker?: string;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const titleOverlayDefaults: TitleOverlayProps = {
  title: "A lei do descanso",
  subtitle: "Estatuto do Motorista Profissional",
  kicker: "Fatos Mecânicos",
  durationInSeconds: 4,
  theme: {},
};

// Neon palette, glow builders and easings come from ./neon (shared design system
// extracted from the approved CompareOverlay redesign).

// ─── FAINT TECH GRID (very low alpha, reinforces high-tech feel) ─────────────
const TechGrid: React.FC<{ opacity: number }> = ({ opacity }) => (
  <AbsoluteFill
    style={{
      opacity,
      backgroundImage: `linear-gradient(${GRID_LINE} 1px, transparent 1px), linear-gradient(90deg, ${GRID_LINE} 1px, transparent 1px)`,
      backgroundSize: "72px 72px",
      maskImage:
        "radial-gradient(120% 80% at 50% 42%, rgba(0,0,0,0.9), transparent 70%)",
      WebkitMaskImage:
        "radial-gradient(120% 80% at 50% 42%, rgba(0,0,0,0.9), transparent 70%)",
      pointerEvents: "none",
    }}
  />
);

export const TitleOverlay: React.FC<TitleOverlayProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const out = outro(frame, durationInFrames, Math.round(fps * 0.45));

  // ── Container entrance (subtle lift, premium ease) ──
  const containerSpring = spring({
    frame,
    fps,
    config: { damping: 28, stiffness: 210, mass: 0.85 },
    durationInFrames: fps,
  });

  // ── Scrim fades in with editorial ease, stays until outro ──
  const scrimP = prog(frame, 0, Math.round(fps * 0.5), PREMIUM);
  const scrim = scrimP * out;

  // ── Header choreography (PRESERVED stagger timing) ──
  // Eyebrow: 0ms, 400ms
  const ebP = prog(frame, 0, Math.round(fps * 0.4), CRISP);
  // Title: clips upward from overflow:hidden container, 80ms delay, 500ms
  const titleP = prog(frame, Math.round(fps * 0.08), Math.round(fps * 0.5), CRISP);
  // Rule line: grows from 0 → full width, 160ms after title start
  const ruleP = prog(frame, Math.round(fps * 0.35), Math.round(fps * 0.4), CRISP);
  // Subtitle: 80ms after rule
  const subP = prog(frame, Math.round(fps * 0.55), Math.round(fps * 0.38), CRISP);

  // Glow "breathes" up as the title settles in (0 at start → ~1 once revealed).
  const titleGlow = titleP;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "transparent",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      {/* ── Near-black neon scrim: darkens footage without fully covering it ── */}
      <AbsoluteFill
        style={{
          background:
            "radial-gradient(120% 92% at 50% 44%, rgba(6,5,16,0.95) 0%, rgba(6,5,16,0.70) 45%, rgba(6,5,16,0.34) 100%)",
          opacity: scrim,
        }}
      />

      {/* ── Twin ambient neon blooms (cyan top-left, magenta bottom-right) ── */}
      <AbsoluteFill
        style={{
          background: `radial-gradient(46% 42% at 26% 30%, ${CYAN_GLOW}0.20) 0%, transparent 62%)`,
          opacity: scrimP * out,
          pointerEvents: "none",
        }}
      />
      <AbsoluteFill
        style={{
          background: `radial-gradient(46% 42% at 76% 70%, ${MAGENTA_GLOW}0.18) 0%, transparent 62%)`,
          opacity: scrimP * out,
          pointerEvents: "none",
        }}
      />

      {/* ── Faint high-tech grid ── */}
      <TechGrid opacity={scrimP * out * 0.9} />

      {/* ── Vignette reinforcement ── */}
      <AbsoluteFill
        style={{
          background:
            "radial-gradient(140% 110% at 50% 50%, transparent 38%, rgba(0,0,0,0.55) 100%)",
          opacity: scrimP * out,
        }}
      />

      {/* ── Content (lifted into the upper/centre band; caption-safe) ── */}
      <div
        style={{
          position: "relative",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          padding: "0 140px",
          // Sit in the upper-centre band, clear of the bottom ~22% caption zone.
          marginTop: -96,
          opacity: out,
          transform: `translateY(${(1 - containerSpring) * 40}px)`,
        }}
      >
        {/* ── Eyebrow / kicker: glowing pill between neon accent dashes ── */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 20,
            opacity: ebP,
            marginBottom: 36,
            transform: `translateY(${(1 - ebP) * -14}px)`,
          }}
        >
          <div
            style={{
              width: 64,
              height: 4,
              borderRadius: 3,
              background: `linear-gradient(90deg, transparent, ${NEON_CYAN})`,
              boxShadow: `0 0 10px ${CYAN_GLOW}0.9), 0 0 24px ${CYAN_GLOW}0.45)`,
            }}
          />
          <span
            style={{
              fontFamily: t.fontBody,
              fontWeight: 700,
              fontSize: 26,
              letterSpacing: 8,
              textTransform: "uppercase",
              color: NEON_CYAN,
              textShadow: `0 0 16px ${CYAN_GLOW}0.85), 0 0 36px ${CYAN_GLOW}0.4)`,
              whiteSpace: "nowrap",
            }}
          >
            {props.kicker ?? "Fatos Mecânicos"}
          </span>
          <div
            style={{
              width: 64,
              height: 4,
              borderRadius: 3,
              background: `linear-gradient(270deg, transparent, ${NEON_MAGENTA})`,
              boxShadow: `0 0 10px ${MAGENTA_GLOW}0.9), 0 0 24px ${MAGENTA_GLOW}0.45)`,
            }}
          />
        </div>

        {/* ── Title: clips upward from overflow:hidden wrapper (premium reveal) ── */}
        <div style={{ overflow: "hidden", paddingBottom: 24, position: "relative" }}>
          <div
            style={{
              fontFamily: t.fontDisplay,
              fontWeight: 800,
              fontSize: 132,
              lineHeight: 1.04,
              letterSpacing: -3.5,
              color: TEXT_BRIGHT,
              textAlign: "center",
              maxWidth: 1500,
              transform: `translateY(${(1 - titleP) * 118}px)`,
              opacity: titleP,
              // Layered neon bloom: cyan core glow + magenta outer halo + depth.
              textShadow: [
                `0 0 ${22 + titleGlow * 26}px ${CYAN_GLOW}${0.55 * titleGlow})`,
                `0 0 ${48 + titleGlow * 44}px ${CYAN_GLOW}${0.34 * titleGlow})`,
                `0 0 ${96 + titleGlow * 70}px ${MAGENTA_GLOW}${0.24 * titleGlow})`,
                "0 22px 64px rgba(0,0,0,0.7)",
              ].join(", "),
            }}
          >
            {props.title}
          </div>
        </div>

        {/* ── Accent rule: grows from centre, cyan→magenta, with glowing nodes ── */}
        <div
          style={{
            position: "relative",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            marginTop: 30,
            opacity: ruleP,
          }}
        >
          {/* glowing left node */}
          <div
            style={{
              width: 12,
              height: 12,
              borderRadius: "50%",
              background: NEON_CYAN,
              boxShadow: neonTextGlow(CYAN_RGB, ruleP),
              transform: `scale(${ruleP})`,
              marginRight: 6,
            }}
          />
          <div
            style={{
              height: 6,
              width: ruleP * 420,
              borderRadius: 3,
              background: `linear-gradient(90deg, ${NEON_CYAN}, ${NEON_MAGENTA})`,
              boxShadow: [
                `0 0 12px ${CYAN_GLOW}0.85)`,
                `0 0 28px ${CYAN_GLOW}0.45)`,
                `0 0 48px ${MAGENTA_GLOW}0.35)`,
              ].join(", "),
            }}
          />
          {/* glowing right node */}
          <div
            style={{
              width: 12,
              height: 12,
              borderRadius: "50%",
              background: NEON_MAGENTA,
              boxShadow: neonTextGlow(MAGENTA_RGB, ruleP),
              transform: `scale(${ruleP})`,
              marginLeft: 6,
            }}
          />
        </div>

        {/* ── Subtitle: slide up + fade, soft cyan-tinted glow ── */}
        {props.subtitle ? (
          <div
            style={{
              fontFamily: t.fontBody,
              fontWeight: 500,
              fontSize: 44,
              color: TEXT_DIM,
              marginTop: 32,
              opacity: subP,
              textAlign: "center",
              maxWidth: 1200,
              lineHeight: 1.18,
              transform: `translateY(${(1 - subP) * 16}px)`,
              letterSpacing: -0.2,
              textShadow: `0 0 26px ${glow(NEON_CYAN, 0.18 * subP)}, 0 2px 14px rgba(0,0,0,0.7)`,
            }}
          >
            {props.subtitle}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
