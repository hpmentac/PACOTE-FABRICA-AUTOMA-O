import { sora, inter } from "./fonts";

export type Theme = {
  bg: string;
  bg2: string;
  surface: string;
  surfaceBorder: string;
  accent: string;
  accent2: string;
  text: string;
  textDim: string;
  hairline: string;
  fontDisplay: string;
  fontBody: string;
};

// Default: dark premium teal+amber do Fatos Mecânicos. Sobrescrevível por config.graphic.theme.
export const defaultTheme: Theme = {
  bg: "#0A0D13",
  bg2: "#0E141E",
  surface: "rgba(255,255,255,0.045)",
  surfaceBorder: "rgba(255,255,255,0.09)",
  accent: "#FF7A45",
  accent2: "#34D6C4",
  text: "#F3F6FB",
  textDim: "#8B95A7",
  hairline: "rgba(255,255,255,0.10)",
  fontDisplay: sora,
  fontBody: inter,
};

export const mergeTheme = (t?: Partial<Theme>): Theme => ({ ...defaultTheme, ...(t ?? {}) });
