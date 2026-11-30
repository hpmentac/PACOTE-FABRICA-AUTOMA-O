import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { mergeTheme, Theme } from "../theme";
import { Stage, Eyebrow } from "../ui";
import { prog, outro, EASE_OUT } from "../anim";

export type TitleCardProps = {
  title: string;
  subtitle?: string;
  kicker?: string;
  durationInSeconds: number;
  theme?: Partial<Theme>;
};

export const titleDefaults: TitleCardProps = {
  title: "Freio a ar",
  subtitle: "como 40 toneladas param com segurança",
  kicker: "Fatos Mecânicos",
  durationInSeconds: 4,
  theme: {},
};

export const TitleCard: React.FC<TitleCardProps> = (props) => {
  const t = mergeTheme(props.theme);
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const o = outro(frame, durationInFrames, Math.round(fps * 0.5));
  const ebP = prog(frame, 0, fps * 0.5);
  const titleP = prog(frame, fps * 0.12, fps * 0.85, EASE_OUT);
  const ruleP = prog(frame, fps * 0.5, fps * 0.7);
  const subP = prog(frame, fps * 0.72, fps * 0.6);

  return (
    <Stage t={t} frame={frame} glow="center">
      <AbsoluteFill style={{ opacity: o, justifyContent: "center", alignItems: "center", padding: "0 140px" }}>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
          <div style={{ marginBottom: 42 }}>
            <Eyebrow t={t} opacity={ebP} tx={(1 - ebP) * -20}>
              {props.kicker ?? "Fatos Mecânicos"}
            </Eyebrow>
          </div>
          <div style={{ overflow: "hidden", paddingBottom: 16 }}>
            <div
              style={{
                fontFamily: t.fontDisplay,
                fontWeight: 800,
                fontSize: 150,
                lineHeight: 1.03,
                letterSpacing: -3,
                color: t.text,
                textAlign: "center",
                maxWidth: 1480,
                transform: `translateY(${(1 - titleP) * 132}px)`,
                opacity: titleP,
                textShadow: "0 30px 90px rgba(0,0,0,0.5)",
              }}
            >
              {props.title}
            </div>
          </div>
          <div
            style={{
              height: 8,
              width: ruleP * 460,
              borderRadius: 4,
              background: `linear-gradient(90deg, ${t.accent}, ${t.accent2})`,
              marginTop: 40,
              boxShadow: `0 0 32px ${t.accent}66`,
            }}
          />
          {props.subtitle ? (
            <div
              style={{
                fontFamily: t.fontBody,
                fontWeight: 500,
                fontSize: 50,
                color: t.textDim,
                marginTop: 38,
                opacity: subP,
                textAlign: "center",
                maxWidth: 1200,
                lineHeight: 1.3,
              }}
            >
              {props.subtitle}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    </Stage>
  );
};
