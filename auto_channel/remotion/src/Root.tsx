import React from "react";
import { Composition } from "remotion";
import { StatCallout, statDefaults } from "./compositions/StatCallout";
import { CompareBars, compareDefaults } from "./compositions/CompareBars";
import { ProcessSteps, processDefaults } from "./compositions/ProcessSteps";
import { TitleCard, titleDefaults } from "./compositions/TitleCard";
import { StatOverlay, statOverlayDefaults } from "./compositions/StatOverlay";
import { CompareOverlay, compareOverlayDefaults } from "./compositions/CompareOverlay";
import { ProcessOverlay, processOverlayDefaults } from "./compositions/ProcessOverlay";
import { LowerThird, lowerThirdDefaults } from "./compositions/LowerThird";
import { TitleOverlay, titleOverlayDefaults } from "./compositions/TitleOverlay";
import { PeriodCard, periodCardDefaults } from "./compositions/PeriodCard";

const FPS = 30;
const W = 1920;
const H = 1080;

// Duracao vem das props (durationInSeconds), setada por cena pelo Python.
const calc = ({ props }: { props: { durationInSeconds?: number } }) => ({
  durationInFrames: Math.max(1, Math.round((props.durationInSeconds ?? 5) * FPS)),
});

export const RemotionRoot: React.FC = () => (
  <>
    <Composition
      id="StatCallout"
      component={StatCallout as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={statDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="CompareBars"
      component={CompareBars as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={compareDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="ProcessSteps"
      component={ProcessSteps as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={processDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="TitleCard"
      component={TitleCard as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={titleDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="StatOverlay"
      component={StatOverlay as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={statOverlayDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="CompareOverlay"
      component={CompareOverlay as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={compareOverlayDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="ProcessOverlay"
      component={ProcessOverlay as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={processOverlayDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="LowerThird"
      component={LowerThird as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={lowerThirdDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="TitleOverlay"
      component={TitleOverlay as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={titleOverlayDefaults}
      calculateMetadata={calc}
    />
    <Composition
      id="PeriodCard"
      component={PeriodCard as React.FC}
      fps={FPS}
      width={W}
      height={H}
      defaultProps={periodCardDefaults}
      calculateMetadata={calc}
    />
  </>
);
