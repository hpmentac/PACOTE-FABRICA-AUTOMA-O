import React from "react";
import { AbsoluteFill, interpolate } from "remotion";
import { Theme } from "./theme";
import { EASE_INOUT } from "./anim";

/**
 * Stage = fundo premium consistente: gradiente escuro + 1 glow de accent (foco),
 * dot-grid técnico sutil com máscara radial, glow secundário frio e vinheta.
 * Dá profundidade e unidade visual sem poluir.
 */
export const Stage: React.FC<{
  t: Theme;
  frame: number;
  glow?: "left" | "center" | "right";
  children?: React.ReactNode;
}> = ({ t, frame, glow = "left", children }) => {
  const drift = interpolate(frame, [0, 260], [0, 1], { easing: EASE_INOUT, extrapolateRight: "clamp" });
  const gx = glow === "center" ? "50%" : glow === "right" ? "80%" : "20%";
  const mask = "radial-gradient(125% 95% at 50% 38%, black 38%, transparent 92%)";
  return (
    <AbsoluteFill style={{ backgroundColor: t.bg, overflow: "hidden" }}>
      <AbsoluteFill style={{ background: `linear-gradient(155deg, ${t.bg2} 0%, ${t.bg} 72%)` }} />
      <div
        style={{
          position: "absolute",
          width: 1500,
          height: 1500,
          left: `calc(${gx} - 750px)`,
          top: `${-34 + drift * 4}%`,
          borderRadius: "50%",
          background: t.accent,
          opacity: 0.15,
          filter: "blur(210px)",
        }}
      />
      <div
        style={{
          position: "absolute",
          width: 1150,
          height: 1150,
          right: `${-22 + drift * 4}%`,
          bottom: "-32%",
          borderRadius: "50%",
          background: t.accent2,
          opacity: 0.1,
          filter: "blur(210px)",
        }}
      />
      <AbsoluteFill
        style={{
          backgroundImage: `radial-gradient(circle at center, ${t.hairline} 1px, transparent 1.5px)`,
          backgroundSize: "48px 48px",
          opacity: 0.55,
          maskImage: mask,
          WebkitMaskImage: mask,
        }}
      />
      <AbsoluteFill
        style={{ background: "radial-gradient(130% 100% at 50% 42%, transparent 56%, rgba(0,0,0,0.58) 100%)" }}
      />
      {children}
    </AbsoluteFill>
  );
};

/** Eyebrow/kicker: tick com gradiente + rótulo em caixa-alta espaçada. Dá estrutura editorial. */
export const Eyebrow: React.FC<{ t: Theme; children: React.ReactNode; opacity?: number; tx?: number }> = ({
  t,
  children,
  opacity = 1,
  tx = 0,
}) => (
  <div style={{ display: "flex", alignItems: "center", gap: 18, opacity, transform: `translateX(${tx}px)` }}>
    <div style={{ width: 52, height: 5, borderRadius: 3, background: `linear-gradient(90deg, ${t.accent}, ${t.accent2})` }} />
    <span
      style={{
        fontFamily: t.fontBody,
        fontWeight: 700,
        fontSize: 28,
        letterSpacing: 7,
        textTransform: "uppercase",
        color: t.textDim,
      }}
    >
      {children}
    </span>
  </div>
);
