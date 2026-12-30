// Colours of the numbered entities.
import * as THREE from 'three';

export interface Palette {
  accent: number;
  pickLine: number;
  hover: number;
  base: number;
  edge: number;
  ghostEdge: number;
  load: number;
  support: number;
  keepIn: number;
  keepOut: number;
  refBody: number;
  resultBase: number;
}

// One light theme: white page, light-blue part, red loads, dark-blue supports, yellow picks,
// green keep-in, black keep-out. Red is also the UI accent (styles.css).
export const PALETTE: Palette = {
  accent: 0xffc700, // picked = yellow
  pickLine: 0xb38b00, // its outline: dark yellow (styles.css --pick-line)
  hover: 0xffe266,
  base: 0xbcdcf7, // the part: light blue
  edge: 0x2b3a4a,
  ghostEdge: 0x8a96a5,
  load: 0xe0201b,
  support: 0x1d3a8a,
  keepIn: 0x2e9e4f,
  keepOut: 0x111111,
  refBody: 0x9aa3ad,
  resultBase: 0xbcdcf7,
};

const GOLDEN = 0.618033988749895;
const tmp = new THREE.Color();

/** Light blue for every surface, a few percent lighter or darker so neighbours stay apart. */
export function surfaceColor(n: number, out = new THREE.Color()): THREE.Color {
  if (n <= 0) return out.set(PALETTE.base);
  const dl = (((n * GOLDEN) % 1) - 0.5) * 0.05;
  return out.setHSL(206 / 360, 0.8, 0.86 + dl, THREE.SRGBColorSpace);
}

/** Result regions: muted steel blues in three lightness steps (yellow, red, green, black and the dark support blue
 *  mean something else). Neighbours differ mostly in lightness; the tags and the tree name them. */
const REGION_L = [0.5, 0.63, 0.76];

export function regionColor(n: number, out = new THREE.Color()): THREE.Color {
  if (n <= 0) return out.set(PALETTE.resultBase);
  const h = (200 + ((n * GOLDEN) % 1) * 16) / 360;
  return out.setHSL(h, 0.22, REGION_L[n % 3]!, THREE.SRGBColorSpace);
}

export function mix(a: THREE.Color, hex: number, t: number): THREE.Color {
  return a.lerp(tmp.set(hex), t);
}

// density preview: pale grey-blue (void) -> mid grey (solid); never the support's dark blue
export const DENSITY_RAMP = [0xe6ecf2, 0x6e7781] as const;
const RAMP = DENSITY_RAMP.map((h) => new THREE.Color(h));

export function densityColor(t: number, out = new THREE.Color()): THREE.Color {
  return out.copy(RAMP[0]!).lerp(RAMP[1]!, Math.min(1, Math.max(0, t)));
}

/** CSS hex of a palette entry (labels and chips use the same colours as the 3D markers). */
export const css = (hex: number) => `#${hex.toString(16).padStart(6, '0')}`;
