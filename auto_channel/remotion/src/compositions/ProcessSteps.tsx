import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { mergeTheme, Theme } from "../theme";
import { Stage, Eyebrow } from "../ui";
import { prog, outro, EASE_OUT } from "../anim";

export type ProcessStepsProps = {
  title?: string;
  kicker?: string;
  steps: string[];
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const processDefaults: ProcessStepsProps = {
  title: "Como o ar vira frenagem",
  kicker: "Passo a passo",
  steps: ["Compressor enche os tanques", "Pedal abre a válvula", "Ar enche a câmara", "Came-S abre as lonas", "A roda desacelera"],
  durationInSeconds: 6,
  theme: {},
};

export const ProcessSteps: React.FC<ProcessStepsProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const steps = props.steps ?? [];
  const n = steps.length;
  const o = outro(frame, durationInFrames, Math.round(fps * 0.5));
  const headP = prog(frame, 0, fps * 0.5);

  const nodeSize = 84;
  const rowGap = 30;
  const rowH = nodeSize + rowGap;
  const lineFull = Math.max(0, n - 1) * rowH;
  const fillP = prog(frame, Math.round(fps * 0.25), Math.max(1, n - 1) * Math.round(fps * 0.34) + Math.round(fps * 0.3));

  return (
    <Stage t={t} frame={frame} glow="left">
      <AbsoluteFill style={{ opacity: o, padding: "98px 160px", flexDirection: "column", justifyContent: "center" }}>
        <Eyebrow t={t} opacity={headP} tx={(1 - headP) * -20}>
          {props.kicker ?? "Passo a passo"}
        </Eyebrow>
        {props.title ? (
          <div
            style={{
              fontFamily: t.fontDisplay,
              fontWeight: 800,
              fontSize: 78,
              letterSpacing: -1,
              color: t.text,
              marginTop: 24,
              marginBottom: 58,
              opacity: headP,
            }}
          >
            {props.title}
          </div>
        ) : null}
        <div style={{ position: "relative" }}>
          {n > 1 ? (
            <>
              <div style={{ position: "absolute", left: nodeSize / 2 - 2, top: nodeSize / 2, width: 4, height: lineFull, background: t.hairline, borderRadius: 2 }} />
              <div
                style={{
                  position: "absolute",
                  left: nodeSize / 2 - 2,
                  top: nodeSize / 2,
                  width: 4,
                  height: lineFull * fillP,
                  background: `linear-gradient(180deg, ${t.accent}, ${t.accent2})`,
                  borderRadius: 2,
                  boxShadow: `0 0 22px ${t.accent}55`,
                }}
              />
            </>
          ) : null}
          <div style={{ display: "flex", flexDirection: "column", gap: rowGap }}>
            {steps.map((s, idx) => {
              const start = idx * Math.round(fps * 0.34);
              const p = prog(frame, start, fps * 0.6, EASE_OUT);
              const last = idx === n - 1;
              return (
                <div
                  key={idx}
                  style={{ display: "flex", alignItems: "center", gap: 34, height: nodeSize, opacity: p, transform: `translateX(${(1 - p) * -44}px)` }}
                >
                  <div
                    style={{
                      width: nodeSize,
                      height: nodeSize,
                      borderRadius: 24,
                      flexShrink: 0,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontFamily: t.fontDisplay,
                      fontWeight: 800,
                      fontSize: 42,
                      color: last ? t.bg : t.text,
                      background: last ? t.accent : t.surface,
                      border: `2px solid ${last ? t.accent : t.surfaceBorder}`,
                      boxShadow: last ? `0 0 40px ${t.accent}66` : "none",
                      zIndex: 2,
                    }}
                  >
                    {idx + 1}
                  </div>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      height: nodeSize,
                      padding: "0 34px",
                      borderRadius: 20,
                      background: t.surface,
                      border: `1px solid ${t.surfaceBorder}`,
                      fontFamily: t.fontBody,
                      fontWeight: 600,
                      fontSize: 46,
                      color: t.text,
                    }}
                  >
                    {s}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </AbsoluteFill>
    </Stage>
  );
};
