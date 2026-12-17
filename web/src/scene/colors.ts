// Colours of the numbered entities. Surface patches are deliberately muted (they only need to tell neighbours
// apart); the selection is the one saturated colour in the scene.
import * as THREE from 'three';

export interface Palette {
  accent: number;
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

export const LIGHT: Palette = {
  accent: 0x1f6feb,
  hover: 0x58a6ff,
  base: 0xc3cad3,
  edge: 0x26303c,
  ghostEdge: 0x56657a,
  load: 0xd92d3a,
  support: 0x1f8a3b,
  keepIn: 0x0f9d8a, // teal: not the selection blue
  keepOut: 0xd9363e,
  refBody: 0x8a7bd8,
  resultBase: 0xb9c1cc,
};

export const DARK: Palette = {
  accent: 0x4c9aff,
  hover: 0x8cc4ff,
  base: 0x6b7686,
  edge: 0x0c1118,
  ghostEdge: 0x9fb0c6,
  load: 0xff5c63,
  support: 0x3fcf6b,
  keepIn: 0x3cc8b4,
  keepOut: 0xff6b6b,
  refBody: 0xb0a4ff,
  resultBase: 0x8893a3,
};

const GOLDEN = 0.618033988749895;
const tmp = new THREE.Color();
// hues 190-250 deg are left to the selection accent (and its hover): entity colours never come close to it
const ACCENT_BAND: [number, number] = [190 / 360, 250 / 360];

/** Spread `h` (0..1) over the hue circle minus the accent band. */
export function offAccentHue(h: number): number {
  const [lo, hi] = ACCENT_BAND;
  const x = h * (1 - (hi - lo));
  return x < lo ? x : x + (hi - lo);
}

/** Muted, well-separated hue per surface number (0 = not part of a numbered surface). */
export function surfaceColor(n: number, dark: boolean, out = new THREE.Color()): THREE.Color {
  if (n <= 0) return out.set(dark ? DARK.base : LIGHT.base);
  const h = offAccentHue((n * GOLDEN + 0.08) % 1);
  return out.setHSL(h, dark ? 0.22 : 0.3, dark ? 0.46 : 0.76, THREE.SRGBColorSpace);
}

/** Stronger hue per result region (members must read against each other). */
export function regionColor(n: number, dark: boolean, out = new THREE.Color()): THREE.Color {
  if (n <= 0) return out.set(dark ? DARK.resultBase : LIGHT.resultBase);
  const h = offAccentHue((n * GOLDEN + 0.55) % 1);
  return out.setHSL(h, dark ? 0.45 : 0.5, dark ? 0.52 : 0.6, THREE.SRGBColorSpace);
}

export function mix(a: THREE.Color, hex: number, t: number): THREE.Color {
  return a.lerp(tmp.set(hex), t);
}

// 8-stop viridis (matplotlib, i/7) for the density preview
const VIRIDIS = [0x440154, 0x46327e, 0x365c8d, 0x277f8e, 0x1fa187, 0x4ac16d, 0x9fda3a, 0xfde725].map((h) => new THREE.Color(h));

export function viridis(t: number, out = new THREE.Color()): THREE.Color {
  const x = Math.min(1, Math.max(0, t)) * (VIRIDIS.length - 1);
  const k = Math.min(VIRIDIS.length - 2, Math.floor(x));
  return out.copy(VIRIDIS[k]!).lerp(VIRIDIS[k + 1]!, x - k);
}

/** CSS hex of a palette entry (labels and chips use the same colours as the 3D markers). */
export const css = (hex: number) => `#${hex.toString(16).padStart(6, '0')}`;
