import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { Theme } from "../theme";
import { cormorant, cormorantItalic } from "../fonts";
import { prog, outro, EASE_OUT } from "../anim";
import {
  PARCHMENT,
  PARCHMENT_DIM,
  GOLD,
  GOLD_DIM,
  CRIMSON,
  AMBER,
  INK_RGBA,
  engrave,
} from "./period";

// OVERLAY de ÉPOCA (fundo transparente — ProRes 4444 alpha, composto sobre o footage).
// Cartela sóbria e tipográfica à luz de vela para DRAMA HISTÓRICO. SEM neon, SEM grade,
// SEM número/stat/processo (esse é o pack do Fatos Mecânicos). Três variantes:
//   open  → ABERTURA: kicker (canal) + título do episódio + régua + ano/local
//   act   → VIRADA de ato: fleurão + título curto do ato + subtítulo opcional
//   moral → FECHO: provérbio em itálico entre réguas de ouro, sem kicker
// Caption-safe: conteúdo na faixa superior/central, longe dos ~22% de baixo (legenda).
export type PeriodVariant = "open" | "act" | "moral";

export type PeriodCardProps = {
  variant?: PeriodVariant;
  title: string;
  subtitle?: string;
  kicker?: string;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const periodCardDefaults: PeriodCardProps = {
  variant: "open",
  title: "A Ceia de Natal",
  subtitle: "Vale do Paraíba, 1888",
  kicker: "Ecos da Senzala",
  durationInSeconds: 6,
  theme: {},
};

// ── régua horizontal fina que cresce do centro, com nó em losango ──
const Rule: React.FC<{ p: number; width: number; color?: string }> = ({
  p,
  width,
  color = GOLD,
}) => (
  <div
    style={{
      display: "flex",
      alignItems: "center",
      justifyContent: "center",
      opacity: p,
      marginTop: 26,
      marginBottom: 26,
    }}
  >
    <div style={{ height: 2, width: (width / 2) * p, background: `linear-gradient(90deg, transparent, ${color})` }} />
    <div
      style={{
        width: 12,
        height: 12,
        margin: "0 12px",
        transform: `rotate(45deg) scale(${p})`,
        background: color,
        boxShadow: `0 0 14px ${AMBER}${0.5 * p})`,
      }}
    />
    <div style={{ height: 2, width: (width / 2) * p, background: `linear-gradient(270deg, transparent, ${color})` }} />
  </div>
);

export const PeriodCard: React.FC<PeriodCardProps> = (props) => {
  const variant: PeriodVariant = props.variant ?? "open";
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const out = outro(frame, durationInFrames, Math.round(fps * 0.55));
  // Ritmo LENTO/contemplativo (drama respira): scrim ~0.7s, elementos em escadinha.
  const scrimP = prog(frame, 0, Math.round(fps * 0.7), EASE_OUT);
  const scrim = scrimP * out;
  const kP = prog(frame, Math.round(fps * 0.15), Math.round(fps * 0.6), EASE_OUT);
  const titleP = prog(frame, Math.round(fps * 0.3), Math.round(fps * 0.8), EASE_OUT);
  const ruleP = prog(frame, Math.round(fps * 0.6), Math.round(fps * 0.6), EASE_OUT);
  const subP = prog(frame, Math.round(fps * 0.85), Math.round(fps * 0.7), EASE_OUT);

  const isMoral = variant === "moral";
  const isAct = variant === "act";
  const titleSize = isMoral ? 78 : isAct ? 104 : 128;

  return (
    <AbsoluteFill style={{ backgroundColor: "transparent", justifyContent: "center", alignItems: "center" }}>
      {/* ── Scrim quente de vela: escurece SEM cobrir (footage continua visível) ── */}
      <AbsoluteFill
        style={{
          background:
            "radial-gradient(125% 95% at 50% 46%, rgba(22,12,6,0.88) 0%, rgba(22,12,6,0.60) 46%, rgba(22,12,6,0.26) 100%)",
          opacity: scrim,
        }}
      />
      {/* ── Bloom âmbar único (canto superior — "luz de vela"), sem twin neon ── */}
      <AbsoluteFill
        style={{
          background: `radial-gradient(50% 46% at 50% 30%, ${AMBER}0.16) 0%, transparent 64%)`,
          opacity: scrimP * out,
          pointerEvents: "none",
        }}
      />
      {/* ── Vinheta ── */}
      <AbsoluteFill
        style={{
          background: "radial-gradient(140% 112% at 50% 50%, transparent 40%, rgba(0,0,0,0.6) 100%)",
          opacity: scrimP * out,
        }}
      />
      {/* ── Grão de filme sutil (feTurbulence estático) ── */}
      <AbsoluteFill style={{ opacity: 0.05 * scrim, pointerEvents: "none" }}>
        <svg width="100%" height="100%">
          <filter id="periodGrain">
            <feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" stitchTiles="stitch" />
          </filter>
          <rect width="100%" height="100%" filter="url(#periodGrain)" />
        </svg>
      </AbsoluteFill>

      {/* ── Conteúdo (faixa superior/central; caption-safe) ── */}
      <div
        style={{
          position: "relative",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          padding: "0 150px",
          marginTop: -90,
          opacity: out,
        }}
      >
        {/* Kicker (canal) — versalete dourado entre traços; NÃO na moral */}
        {props.kicker && !isMoral ? (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 18,
              opacity: kP,
              marginBottom: 30,
              transform: `translateY(${(1 - kP) * -12}px)`,
            }}
          >
            <div style={{ width: 54, height: 1, background: `linear-gradient(90deg, transparent, ${GOLD_DIM})` }} />
            <span
              style={{
                fontFamily: cormorant,
                fontWeight: 600,
                fontSize: 30,
                letterSpacing: 10,
                textTransform: "uppercase",
                color: GOLD,
                textShadow: `0 0 20px ${AMBER}0.35), 0 2px 6px rgba(0,0,0,0.7)`,
                whiteSpace: "nowrap",
              }}
            >
              {props.kicker}
            </span>
            <div style={{ width: 54, height: 1, background: `linear-gradient(270deg, transparent, ${GOLD_DIM})` }} />
          </div>
        ) : null}

        {/* Aspa de abertura da moral (ornamento serifado grande) */}
        {isMoral ? (
          <div
            style={{
              fontFamily: cormorant,
              fontSize: 130,
              lineHeight: 0.5,
              color: CRIMSON,
              opacity: kP * 0.9,
              marginBottom: 8,
              textShadow: engrave(0.7),
            }}
          >
            &ldquo;
          </div>
        ) : null}

        {/* Título — serifada de época, dourada (ou creme itálico na moral) */}
        <div style={{ overflow: "hidden", paddingBottom: 18 }}>
          <div
            style={{
              fontFamily: isMoral ? cormorantItalic : cormorant,
              fontStyle: isMoral ? "italic" : "normal",
              fontWeight: isMoral ? 500 : 600,
              fontSize: titleSize,
              lineHeight: 1.08,
              letterSpacing: isMoral ? 0 : 0.5,
              color: isMoral ? PARCHMENT : GOLD,
              textAlign: "center",
              maxWidth: 1500,
              transform: `translateY(${(1 - titleP) * 70}px)`,
              opacity: titleP,
              textShadow: engrave(isMoral ? 0.75 : 0.85),
            }}
          >
            {props.title}
          </div>
        </div>

        {/* Régua ornamental (crimson na moral, ouro no resto) */}
        <Rule p={ruleP} width={isMoral ? 520 : 440} color={isMoral ? CRIMSON : GOLD} />

        {/* Subtítulo — ano/local (open) ou contexto (act); itálico creme */}
        {props.subtitle && !isMoral ? (
          <div
            style={{
              fontFamily: cormorantItalic,
              fontStyle: "italic",
              fontWeight: 500,
              fontSize: 46,
              color: PARCHMENT_DIM,
              marginTop: 4,
              opacity: subP,
              textAlign: "center",
              maxWidth: 1200,
              letterSpacing: 1,
              transform: `translateY(${(1 - subP) * 12}px)`,
              textShadow: `0 2px 12px rgba(0,0,0,0.7)`,
            }}
          >
            {props.subtitle}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
