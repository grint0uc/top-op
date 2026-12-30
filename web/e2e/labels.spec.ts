// Unit tests of the label helpers (no browser needed).
import { expect, test } from '@playwright/test';
import { b64f32, b64u32, compressLabels, kindOf, num, sortLabels, toggleLabel, vec } from '../src/labels';
import { DENSITY_RAMP, PALETTE } from '../src/scene/colors';

test('kinds and ordering: S, B, L, F, R, then by number', () => {
  expect(kindOf('S12')).toBe('S');
  expect(kindOf('R3')).toBe('R');
  expect(kindOf('X1')).toBeNull();
  expect(kindOf('S')).toBeNull();
  expect(sortLabels(['R2', 'S10', 'L1', 'S2', 'F1', 'B2', 'S2'])).toEqual(['S2', 'S10', 'B2', 'L1', 'F1', 'R2']);
});

test('compressLabels gives the range form the AI tools accept', () => {
  expect(compressLabels([])).toBe('');
  expect(compressLabels(['S1'])).toBe('S1');
  expect(compressLabels(['S1', 'S2'])).toBe('S1, S2');
  expect(compressLabels(['S3', 'S1', 'S2', 'S5', 'L1', 'L2', 'L3', 'R7'])).toBe('S1-S3, S5, L1-L3, R7');
});

test('toggleLabel: click replaces or deselects, shift adds or removes', () => {
  expect(toggleLabel([], 'S1', false)).toEqual(['S1']);
  expect(toggleLabel(['S1'], 'S2', false)).toEqual(['S2']);
  expect(toggleLabel(['S1', 'S2'], 'S2', false)).toEqual(['S1']);
  expect(toggleLabel(['S2'], 'S1', true)).toEqual(['S1', 'S2']);
  expect(toggleLabel(['S1', 'S2'], 'S1', true)).toEqual(['S2']);
});

test('base64 decoding of the little-endian arrays GET viewer-state sends', () => {
  const f = new Float32Array([1.5, -2, 3.25]);
  const u = new Uint32Array([0, 7, 4294967295]);
  const enc = (a: ArrayBufferView) => Buffer.from(a.buffer, a.byteOffset, a.byteLength).toString('base64');
  expect([...b64f32(enc(f))]).toEqual([1.5, -2, 3.25]);
  expect([...b64u32(enc(u))]).toEqual([0, 7, 4294967295]);
});

test('number formatting for tooltips', () => {
  expect(num(3487.08)).toBe('3487');
  expect(num(28.877)).toBe('28.9');
  expect(num(4)).toBe('4');
  expect(num(0.0812)).toBe('0.081');
  expect(num(null)).toBe('-');
  expect(vec([0, 0, -1])).toBe('(0, 0, -1)');
  expect(vec([1e-12, 1, 0])).toBe('(0, 1, 0)');
});

test('density voxels never take the support colour (nor anything near it)', () => {
  const rgb = (h: number) => [(h >> 16) & 255, (h >> 8) & 255, h & 255];
  const dist = (a: number, b: number) => Math.hypot(...rgb(a).map((v, k) => v - rgb(b)[k]!));
  for (const c of DENSITY_RAMP) expect(dist(c, PALETTE.support)).toBeGreaterThan(90);
});
