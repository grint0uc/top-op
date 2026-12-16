// Entity labels: S# surfaces, B# bodies, L# loads, F# supports (fixtures), R# result regions.
import type { Kind } from './types';

export const KIND_ORDER: readonly Kind[] = ['S', 'B', 'L', 'F', 'R'];
export const KIND_NAMES: Record<Kind, string> = { S: 'Surfaces', B: 'Bodies', L: 'Loads', F: 'Supports', R: 'Regions' };

const RE = /^([SBLFR])(\d+)$/;

export function kindOf(label: string): Kind | null {
  const m = RE.exec(label);
  return m ? (m[1] as Kind) : null;
}

export function numOf(label: string): number {
  const m = RE.exec(label);
  return m ? Number(m[2]) : 0;
}

/** S before B before L before F before R, then by number. */
export function compareLabels(a: string, b: string): number {
  const ka = KIND_ORDER.indexOf(kindOf(a) ?? 'R');
  const kb = KIND_ORDER.indexOf(kindOf(b) ?? 'R');
  return ka - kb || numOf(a) - numOf(b) || a.localeCompare(b);
}

export function sortLabels(labels: Iterable<string>): string[] {
  return [...new Set(labels)].sort(compareLabels);
}

/** "S1, S2, S3, S5, L1" -> "S1-S3, S5, L1" (the form the AI tools accept back). */
export function compressLabels(labels: Iterable<string>): string {
  const sorted = sortLabels(labels);
  const out: string[] = [];
  let i = 0;
  while (i < sorted.length) {
    const first = sorted[i]!;
    const k = kindOf(first);
    let j = i;
    while (j + 1 < sorted.length && k && kindOf(sorted[j + 1]!) === k && numOf(sorted[j + 1]!) === numOf(sorted[j]!) + 1) j++;
    out.push(j > i + 1 ? `${first}-${sorted[j]}` : j === i + 1 ? `${first}, ${sorted[j]}` : first);
    i = j + 1;
  }
  return out.join(', ');
}

/** Click on `label`: a selected label is deselected; an unselected one replaces the selection, or with `add`
 *  (shift-click, Enter in the list) joins it. */
export function toggleLabel(current: readonly string[], label: string, add: boolean): string[] {
  if (current.includes(label)) return current.filter((l) => l !== label);
  return add ? sortLabels([...current, label]) : [label];
}

/** Decode base64 into a typed array of the given element type (little-endian, as the server writes it). */
export function b64bytes(s: string): Uint8Array {
  const bin = atob(s);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function b64f32(s: string): Float32Array {
  const b = b64bytes(s);
  return new Float32Array(b.buffer, b.byteOffset, b.byteLength >> 2);
}

export function b64u32(s: string): Uint32Array {
  const b = b64bytes(s);
  return new Uint32Array(b.buffer, b.byteOffset, b.byteLength >> 2);
}

const fmt = (x: number) => (Math.abs(x) >= 100 ? x.toFixed(0) : Math.abs(x) >= 10 ? x.toFixed(1) : x.toPrecision(2).replace(/\.?0+$/, ''));
export const num = (x: number | undefined | null): string => (x == null || !Number.isFinite(x) ? '-' : fmt(x));
export const vec = (v: readonly number[] | null | undefined): string => (v ? `(${v.map((x) => num(Math.abs(x) < 1e-9 ? 0 : x)).join(', ')})` : '-');
