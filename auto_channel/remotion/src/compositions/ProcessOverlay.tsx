import React from "react";
import {
  AbsoluteFill,
  useCurrentFrame,
  useVideoConfig,
  spring,
} from "remotion";
import { mergeTheme, Theme } from "../theme";
import { outro, prog } from "../anim";
import {
  NEON_CYAN,
  NEON_MAGENTA,
  CYAN_GLOW,
  MAGENTA_GLOW,
  BG_PANEL,
  GRID_LINE,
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
// Steps reveal sequentially with premium stagger across riseInSeconds.
// NEON design system (shared via ./neon — matches CompareOverlay exactly):
//   electric cyan -> magenta, near-black frosted panel, layered glow/bloom,
//   big glowing Sora numbers. Panel lives in the upper/center region so the
//   bottom ~22% caption zone stays clear.
export type ProcessOverlayProps = {
  title?: string;
  kicker?: string;
  steps: string[];
  riseInSeconds?: number;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const processOverlayDefaults: ProcessOverlayProps = {
  title: "Como funciona",
  kicker: "Passo a passo",
  steps: [
    "Compressor enche os tanques",
    "Pedal abre a válvula",
    "Ar aciona a câmara",
    "A roda desacelera",
  ],
  riseInSeconds: 1.5,
  durationInSeconds: 5,
  theme: {},
};

// Easings come from ./neon (CRISP entrance, OVERSHOOT pop-in for badges).
const POP_IN = OVERSHOOT;

// Premium stagger: 80ms between steps, each step ~360ms duration.
const STEP_STAGGER_MS = 80;
const STEP_DUR_MS = 360;

// Each step's badge cycles cyan -> magenta along the sequence so the eye is
// led down the list (the approved "cyan->magenta" badge gradient direction).
const stepColor = (idx: number, n: number): string => {
  if (n <= 1) return NEON_CYAN;
  const tone = idx / (n - 1); // 0 = cyan, 1 = magenta
  // mix cyan(0,229,255) -> magenta(255,46,196)
  const r = Math.round(0 + tone * (255 - 0));
  const g = Math.round(229 + tone * (46 - 229));
  const b = Math.round(255 + tone * (196 - 255));
  return `rgb(${r},${g},${b})`;
};
const stepRgb = (idx: number, n: number): string => {
  if (n <= 1) return rgb(NEON_CYAN);
  const tone = idx / (n - 1);
  const r = Math.round(0 + tone * (255 - 0));
  const g = Math.round(229 + tone * (46 - 229));
  const b = Math.round(255 + tone * (196 - 255));
  return `${r},${g},${b}`;
};

// ─── FAINT GRID BACKDROP (matches CompareOverlay's GridLines feel) ───────────
const GridBackdrop: React.FC = () => (
  <div
    style={{
      position: "absolute",
      inset: 0,
      borderRadius: 22,
      overflow: "hidden",
      pointerEvents: "none",
      backgroundImage: `
        linear-gradient(${GRID_LINE} 1px, transparent 1px),
        linear-gradient(90deg, ${GRID_LINE} 1px, transparent 1px)`,
      backgroundSize: "46px 46px",
      maskImage:
        "radial-gradient(120% 120% at 30% 0%, #000 35%, transparent 85%)",
      WebkitMaskImage:
        "radial-gradient(120% 120% at 30% 0%, #000 35%, transparent 85%)",
    }}
  />
);

export const ProcessOverlay: React.FC<ProcessOverlayProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const steps = props.steps ?? [];
  const n = steps.length;
  const out = outro(frame, durationInFrames, Math.round(fps * 0.4));

  // ── Panel entrance: spring from right + lift ──
  const cardSpring = spring({
    frame,
    fps,
    config: { damping: 26, stiffness: 210, mass: 0.85 },
    durationInFrames: fps,
  });
  const tx = (1 - cardSpring) * 80;
  const cardOpacity = cardSpring * out;

  // ── Header choreography: kicker → title → steps ──
  const kickerP = prog(frame, 0, Math.round(fps * 0.35), CRISP);
  const titleP = prog(frame, Math.round(fps * 0.08), Math.round(fps * 0.38), CRISP);

  // ── Step reveal timing (kept from original: stagger across riseInSeconds) ──
  const riseFrames = (props.riseInSeconds ?? 1.5) * fps;
  // Steps START after kicker+title settle (~0.42s).
  const stepsStartFrame = Math.round(fps * 0.42);
  // Spread n steps over the rise window, capped at the premium 80ms gap.
  const dynamicStagger = Math.min(
    (STEP_STAGGER_MS / 1000) * fps,
    (riseFrames - stepsStartFrame) / Math.max(n - 1, 1),
  );
  const stepDurFrames = Math.round((STEP_DUR_MS / 1000) * fps);

  // Layout: keep panel in upper/center so bottom ~22% (caption zone) is clear.
  const PANEL_W = 920;
  const ROW_GAP = 6;

  return (
    <AbsoluteFill style={{ backgroundColor: "transparent" }}>
      <div
        style={{
          position: "absolute",
          right: 84,
          top: 96,
          width: PANEL_W,
          opacity: cardOpacity,
          transform: `translateX(${tx}px)`,
        }}
      >
        <div
          style={{
            position: "relative",
            background: BG_PANEL,
            borderRadius: 22,
            border: `1px solid ${TRACK_BORDER}`,
            padding: "38px 50px 42px 48px",
            boxShadow: [
              `0 0 0 1px ${CYAN_GLOW}0.05)`,
              `0 0 60px ${CYAN_GLOW}0.13)`,
              `0 30px 96px rgba(0,0,0,0.74)`,
              `inset 0 1px 0 ${CYAN_GLOW}0.16)`,
            ].join(", "),
          }}
        >
          {/* Faint cyan grid backdrop */}
          <GridBackdrop />

          {/* Corner ambient glows (cyan top-left, magenta bottom-right) */}
          <div
            style={{
              position: "absolute",
              top: -46,
              left: -46,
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
              bottom: -46,
              right: -46,
              width: 220,
              height: 220,
              background: `radial-gradient(circle, ${MAGENTA_GLOW}0.10) 0%, transparent 70%)`,
              pointerEvents: "none",
              borderRadius: "50%",
            }}
          />

          {/* ── Kicker / Eyebrow ── */}
          <div
            style={{
              position: "relative",
              display: "flex",
              alignItems: "center",
              gap: 14,
              marginBottom: 14,
              opacity: kickerP,
              transform: `translateY(${(1 - kickerP) * -10}px)`,
            }}
          >
            <div
              style={{
                width: 42,
                height: 4,
                borderRadius: 2,
                flexShrink: 0,
                background: `linear-gradient(90deg, ${NEON_CYAN}, ${NEON_MAGENTA})`,
                boxShadow: `0 0 10px ${NEON_CYAN}cc, 0 0 24px ${NEON_CYAN}55, 0 0 44px ${NEON_MAGENTA}33`,
              }}
            />
            <span
              style={{
                fontFamily: t.fontBody,
                fontWeight: 700,
                fontSize: 18,
                letterSpacing: 6,
                textTransform: "uppercase",
                color: `${NEON_CYAN}cc`,
                textShadow: `0 0 18px ${CYAN_GLOW}0.5)`,
              }}
            >
              {props.kicker ?? "Passo a passo"}
            </span>
          </div>

          {/* ── Title ── */}
          {props.title ? (
            <div
              style={{
                position: "relative",
                display: "flex",
                alignItems: "center",
                gap: 16,
                margin: "2px 0 26px",
                opacity: titleP,
                transform: `translateY(${(1 - titleP) * 14}px)`,
              }}
            >
              <div
                style={{
                  width: 5,
                  height: 44,
                  borderRadius: 3,
                  flexShrink: 0,
                  background: `linear-gradient(180deg, ${NEON_CYAN}, ${NEON_MAGENTA})`,
                  boxShadow: `0 0 10px ${NEON_CYAN}cc, 0 0 28px ${NEON_CYAN}66, 0 0 52px ${NEON_MAGENTA}33`,
                }}
              />
              <div
                style={{
                  fontFamily: t.fontDisplay,
                  fontWeight: 800,
                  fontSize: 46,
                  letterSpacing: -1.4,
                  color: TEXT_BRIGHT,
                  lineHeight: 1.06,
                  textShadow: `0 0 34px ${CYAN_GLOW}0.32), 0 2px 14px rgba(0,0,0,0.65)`,
                }}
              >
                {props.title}
              </div>
            </div>
          ) : null}

          {/* ── Step list — sequential premium stagger ── */}
          <div
            style={{
              position: "relative",
              display: "flex",
              flexDirection: "column",
              gap: ROW_GAP,
            }}
          >
            {steps.map((s, idx) => {
              const stepStart = stepsStartFrame + Math.round(idx * dynamicStagger);

              // Row slide + fade (CRISP reveal).
              const p = prog(frame, stepStart, stepDurFrames, CRISP);
              // Badge pop-in slightly behind the row (OVERSHOOT for emphasis).
              const badgeP = prog(
                frame,
                stepStart + Math.round(fps * 0.04),
                Math.round(fps * 0.42),
                POP_IN,
              );

              const isLast = idx === n - 1;
              const isActive = p > 0.55;

              const color = stepColor(idx, n);
              const crgb = stepRgb(idx, n);
              const ambient = badgeP > 0.99 ? 1 : badgeP; // 0..1 bloom factor

              // Connector glow grows as the NEXT step reveals.
              const nextP =
                idx < n - 1
                  ? prog(
                      frame,
                      stepsStartFrame + Math.round((idx + 1) * dynamicStagger),
                      stepDurFrames,
                      CRISP,
                    )
                  : 0;

              return (
                <div key={idx} style={{ position: "relative" }}>
                  {/* Step row */}
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 22,
                      opacity: p,
                      transform: `translateX(${(1 - p) * 26}px)`,
                      padding: "9px 0",
                    }}
                  >
                    {/* Step number badge — neon glow */}
                    <div
                      style={{
                        position: "relative",
                        width: 60,
                        height: 60,
                        borderRadius: 16,
                        flexShrink: 0,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        fontFamily: t.fontDisplay,
                        fontWeight: 800,
                        fontSize: 28,
                        lineHeight: 1,
                        color: "#FFFFFF",
                        background: `linear-gradient(150deg, ${glow(
                          NEON_CYAN,
                          0,
                        )} 0%, rgba(${crgb},0.20) 100%)`,
                        backgroundColor: "rgba(8,6,18,0.55)",
                        border: `1.5px solid rgba(${crgb},${0.45 + ambient * 0.45})`,
                        boxShadow: neonGlowShadow(crgb, ambient, false),
                        transform: `scale(${0.74 + badgeP * 0.26})`,
                        textShadow: neonTextGlow(crgb, ambient * 0.8),
                      }}
                    >
                      {/* Inner radial core so the digit sits on a lit chip */}
                      <div
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: 15,
                          background: `radial-gradient(circle at 50% 40%, rgba(${crgb},0.32) 0%, transparent 70%)`,
                          pointerEvents: "none",
                        }}
                      />
                      <span style={{ position: "relative" }}>{idx + 1}</span>
                    </div>

                    {/* Step text */}
                    <div
                      style={{
                        fontFamily: t.fontDisplay,
                        fontWeight: isActive ? 700 : 600,
                        fontSize: 32,
                        color: isActive ? TEXT_BRIGHT : TEXT_DIM,
                        lineHeight: 1.22,
                        letterSpacing: -0.4,
                        opacity: 0.55 + p * 0.45,
                        textShadow: isActive
                          ? `0 0 22px rgba(${crgb},${ambient * 0.28}), 0 2px 12px rgba(0,0,0,0.8)`
                          : `0 2px 12px rgba(0,0,0,0.8)`,
                      }}
                    >
                      {s}
                    </div>
                  </div>

                  {/* Connector: glowing neon stub between steps */}
                  {!isLast ? (
                    <div
                      style={{
                        marginLeft: 30,
                        width: 2,
                        height: 18,
                        borderRadius: 2,
                        overflow: "hidden",
                        opacity: p,
                      }}
                    >
                      <div
                        style={{
                          width: "100%",
                          height: `${Math.max(0, Math.min(1, nextP)) * 100}%`,
                          background: `linear-gradient(180deg, rgba(${crgb},0.9), ${glow(
                            NEON_MAGENTA,
                            0.0,
                          )})`,
                          backgroundColor: `rgba(${crgb},0.55)`,
                          boxShadow: `0 0 8px rgba(${crgb},0.7), 0 0 18px rgba(${crgb},0.35)`,
                          borderRadius: 2,
                        }}
                      />
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>

          {/* Luminous baseline under the list */}
          <div
            style={{
              position: "relative",
              marginTop: 18,
              height: 2,
              width: "100%",
              background: `linear-gradient(90deg, transparent, ${NEON_CYAN}88 18%, ${NEON_MAGENTA}88 82%, transparent)`,
              boxShadow: [
                `0 0 8px ${CYAN_GLOW}0.5)`,
                `0 0 22px ${MAGENTA_GLOW}0.3)`,
              ].join(", "),
              opacity: titleP * 0.9,
            }}
          />
        </div>
      </div>
    </AbsoluteFill>
  );
};
