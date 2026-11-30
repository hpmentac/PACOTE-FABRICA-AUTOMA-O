import { loadFont as loadSora } from "@remotion/google-fonts/Sora";
import { loadFont as loadInter } from "@remotion/google-fonts/Inter";
import { loadFont as loadCormorant } from "@remotion/google-fonts/CormorantGaramond";

// Display = Sora (grotesk geométrica, premium/técnica). Corpo = Inter.
// Carrega só latin + pesos usados (render rápido).
export const sora = loadSora("normal", {
  weights: ["500", "600", "700", "800"],
  subsets: ["latin"],
}).fontFamily;

export const inter = loadInter("normal", {
  weights: ["400", "500", "600", "700"],
  subsets: ["latin"],
}).fontFamily;

// Cormorant Garamond — serifada de ÉPOCA (mesma família da legenda do drama).
// Usada SÓ pelo PeriodCard (pack de drama histórico), não pelo pack neon.
export const cormorant = loadCormorant("normal", {
  weights: ["400", "500", "600", "700"],
  subsets: ["latin"],
}).fontFamily;

export const cormorantItalic = loadCormorant("italic", {
  weights: ["400", "500", "600"],
  subsets: ["latin"],
}).fontFamily;
