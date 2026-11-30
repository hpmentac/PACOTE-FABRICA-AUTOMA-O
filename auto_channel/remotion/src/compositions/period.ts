// Paleta de ÉPOCA — luz de vela, âmbar/nogueira, sangue seco.
// Contraponto do ./neon (ciano/magenta/tech-grid do Fatos Mecânicos): AQUI nada de
// neon, grade ou glow high-tech. Só ouro envelhecido, creme pergaminho e sangue seco
// sobre um scrim quente de vela. Usado só pelo PeriodCard (canal de drama histórico).

export const PARCHMENT = "#F5E6D3"; // creme pergaminho — texto claro / subtítulo
export const PARCHMENT_DIM = "#D8C3A5";
export const GOLD = "#C9A24B"; // dourado envelhecido — título / kicker / régua
export const GOLD_DIM = "#8A6D2F";
export const CRIMSON = "#7C1F1A"; // sangue seco — acento / ornamento
export const INK = "#160C06"; // marrom-tinta profundo — scrim / contorno

// halo âmbar quente (concatenar alpha + ")" ), ex: `${AMBER}0.3)`
export const AMBER = "rgba(201,162,75,";
export const INK_RGBA = "rgba(22,12,6,";

// Sombra de contorno "gravada" — dá o peso de tipografia de época sem caixa opaca.
export const engrave = (a = 0.85): string =>
  [
    `0 2px 2px ${INK_RGBA}${a})`,
    `0 0 18px ${INK_RGBA}${Math.min(1, a + 0.1)})`,
    `0 12px 40px rgba(0,0,0,0.6)`,
  ].join(", ");
