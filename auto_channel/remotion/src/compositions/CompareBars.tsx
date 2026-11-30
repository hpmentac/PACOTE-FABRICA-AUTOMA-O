import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { mergeTheme, Theme } from "../theme";
import { Stage, Eyebrow } from "../ui";
import { prog, outro, fmt, EASE_OUT } from "../anim";

export type CompareItem = { label: string; value: number; color?: string };

export type CompareBarsProps = {
  title?: string;
  kicker?: string;
  unit?: string;
  items: CompareItem[];
  decimals?: number;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const compareDefaults: CompareBarsProps = {
  title: "Quanto pesa o que precisa parar",
  kicker: "Comparação",
  unit: "t",
  items: [
    { label: "Carro de passeio", value: 1 },
    { label: "Caminhão carregado", value: 40 },
  ],
  decimals: 0,
  durationInSeconds: 6,
  theme: {},
};

export const CompareBars: React.FC<CompareBarsProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const items = props.items ?? [];
  const max = Math.max(...items.map((i) => i.value), 1);
  const palette = [t.accent2, t.accent, "#A78BFA", "#F472B6", "#38BDF8"];
  const o = outro(frame, durationInFrames, Math.round(fps * 0.5));
  const headP = prog(frame, 0, fps * 0.5);

  return (
    <Stage t={t} frame={frame} glow="right">
      <AbsoluteFill style={{ opacity: o, padding: "118px 150px", flexDirection: "column", justifyContent: "center" }}>
        <Eyebrow t={t} opacity={headP} tx={(1 - headP) * -20}>
          {props.kicker ?? "Comparação"}
        </Eyebrow>
        {props.title ? (
          <div
            style={{
              fontFamily: t.fontDisplay,
              fontWeight: 800,
              fontSize: 84,
              letterSpacing: -1,
              color: t.text,
              marginTop: 26,
              marginBottom: 76,
              opacity: headP,
            }}
          >
            {props.title}
          </div>
        ) : null}
        <div style={{ display: "flex", flexDirection: "column", gap: 54 }}>
          {items.map((it, idx) => {
            const start = idx * Math.round(fps * 0.28);
            const p = prog(frame, start, fps * 1.15, EASE_OUT);
            const appear = prog(frame, start, fps * 0.4);
            const widthPct = (it.value / max) * 100 * p;
            const shown = it.value * p;
            const color = it.color ?? palette[idx % palette.length];
            return (
              <div key={idx} style={{ opacity: appear, transform: `translateY(${(1 - appear) * 18}px)` }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", marginBottom: 16 }}>
                  <span style={{ fontFamily: t.fontBody, fontWeight: 600, fontSize: 46, color: t.text }}>{it.label}</span>
                  <span style={{ fontFamily: t.fontDisplay, fontWeight: 700, fontSize: 58, color }}>
                    {fmt(shown, props.decimals ?? 0)}
                    {props.unit ? ` ${props.unit}` : ""}
                  </span>
                </div>
                <div
                  style={{
                    height: 52,
                    borderRadius: 26,
                    background: t.surface,
                    border: `1px solid ${t.surfaceBorder}`,
                    overflow: "hidden",
                  }}
                >
                  <div
                    style={{
                      position: "relative",
                      height: "100%",
                      width: `${widthPct}%`,
                      borderRadius: 26,
                      background: `linear-gradient(90deg, ${color}, ${color}cc)`,
                      boxShadow: `0 0 46px ${color}55`,
                    }}
                  >
                    <div
                      style={{
                        position: "absolute",
                        left: 0,
                        right: 0,
                        top: 0,
                        height: "48%",
                        borderRadius: "26px 26px 40px 40px",
                        background: "linear-gradient(180deg, rgba(255,255,255,0.22), transparent)",
                      }}
                    />
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </AbsoluteFill>
    </Stage>
  );
};
