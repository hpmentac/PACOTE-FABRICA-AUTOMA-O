import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { mergeTheme, Theme } from "../theme";
import { Stage, Eyebrow } from "../ui";
import { prog, outro, fmt, EASE_OUT, POP } from "../anim";

export type StatCalloutProps = {
  value: number;
  unit?: string;
  label?: string;
  sublabel?: string;
  kicker?: string;
  decimals?: number;
  prefix?: string;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const statDefaults: StatCalloutProps = {
  value: 40,
  unit: "toneladas",
  label: "O peso que um único caminhão carrega",
  sublabel: "",
  kicker: "Em números",
  decimals: 0,
  prefix: "",
  durationInSeconds: 5,
  theme: {},
};

export const StatCallout: React.FC<StatCalloutProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const o = outro(frame, durationInFrames, Math.round(fps * 0.5));
  const introScale = interpolate(prog(frame, 0, fps * 0.7, POP), [0, 1], [0.88, 1]);
  const count = props.value * prog(frame, fps * 0.15, fps * 1.0, EASE_OUT);
  const ebP = prog(frame, 0, fps * 0.5);
  const underP = prog(frame, fps * 0.45, fps * 0.7);
  const labelP = prog(frame, fps * 0.6, fps * 0.6);
  const subP = prog(frame, fps * 0.85, fps * 0.6);

  return (
    <Stage t={t} frame={frame} glow="center">
      <AbsoluteFill style={{ opacity: o, justifyContent: "center", alignItems: "center" }}>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", transform: `scale(${introScale})` }}>
          <div style={{ marginBottom: 44 }}>
            <Eyebrow t={t} opacity={ebP} tx={(1 - ebP) * -22}>
              {props.kicker ?? "Em números"}
            </Eyebrow>
          </div>
          <div style={{ display: "flex", alignItems: "baseline", gap: 20 }}>
            <span
              style={{
                fontFamily: t.fontDisplay,
                fontWeight: 800,
                fontSize: 360,
                lineHeight: 0.9,
                letterSpacing: -8,
                color: t.text,
                textShadow: "0 30px 90px rgba(0,0,0,0.55)",
              }}
            >
              {props.prefix ?? ""}
              {fmt(count, props.decimals ?? 0)}
            </span>
            {props.unit ? (
              <span style={{ fontFamily: t.fontDisplay, fontWeight: 700, fontSize: 100, color: t.accent }}>
                {props.unit}
              </span>
            ) : null}
          </div>
          <div
            style={{
              height: 6,
              width: underP * 440,
              borderRadius: 3,
              background: `linear-gradient(90deg, ${t.accent}, ${t.accent2})`,
              marginTop: 26,
              boxShadow: `0 0 34px ${t.accent}66`,
            }}
          />
          {props.label ? (
            <div
              style={{
                fontFamily: t.fontBody,
                fontWeight: 600,
                fontSize: 50,
                color: t.text,
                marginTop: 40,
                textAlign: "center",
                maxWidth: 1300,
                lineHeight: 1.25,
                opacity: labelP,
                transform: `translateY(${(1 - labelP) * 24}px)`,
              }}
            >
              {props.label}
            </div>
          ) : null}
          {props.sublabel ? (
            <div
              style={{
                fontFamily: t.fontBody,
                fontWeight: 400,
                fontSize: 34,
                color: t.textDim,
                marginTop: 16,
                opacity: subP,
                textAlign: "center",
              }}
            >
              {props.sublabel}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    </Stage>
  );
};
