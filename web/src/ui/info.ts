// Short descriptions of the numbered entities: feature-tree columns, the tree icon, the hover tooltip.
import { kindOf, num, vec } from '../labels';
import type { BodyRow, Entities, LoadRow, RegionRow, SupportRow, SurfaceRow } from '../types';
import type { IconName } from './icons';

export type Row = SurfaceRow | BodyRow | LoadRow | SupportRow | RegionRow;

export function indexEntities(e: Entities): Map<string, Row> {
  const m = new Map<string, Row>();
  for (const r of [...e.surfaces, ...e.bodies, ...e.loads, ...e.supports, ...e.regions]) m.set(r.label, r);
  return m;
}

const AXES = ['x', 'y', 'z'];
const ROLE: Record<string, string> = {
  design: 'Design part',
  keep_in: 'Keep-in zone',
  keep_out: 'Keep-out zone',
};
const SURFACE: Record<string, string> = { plane: 'Plane', cylinder: 'Cylinder', sphere: 'Sphere' };
const REGION: Record<string, string> = { member: 'Member', node: 'Node', plate: 'Plate', blob: 'Blob' };

/** "Ø12", "Ø6", "Ø2.5" */
const dia = (r: number) => `Ø${num(2 * r).replace(/\.0$/, '')}`;
const roleName = (b: BodyRow) => ROLE[b.role] ?? 'Reference body';
const surfaceName = (s: SurfaceRow) => SURFACE[s.kind] ?? 'Face';
const regionName = (r: RegionRow) => REGION[r.kind] ?? r.kind;

/** "+X", "−Z" for axis-aligned unit directions, else "(0.6, 0, 0.8)". */
export function axisDir(dir: readonly number[]): string {
  const len = Math.hypot(...dir);
  if (len > 0) {
    const u = dir.map((v) => v / len);
    const i = u.findIndex((v) => Math.abs(Math.abs(v) - 1) < 1e-6);
    if (i >= 0 && u.every((v, j) => j === i || Math.abs(v) < 1e-6)) return `${u[i]! > 0 ? '+' : '−'}${'XYZ'[i]}`;
  }
  return vec(dir);
}

function fixText(f: SupportRow): string {
  const fixed = AXES.filter((_, i) => f.fix[i]);
  return fixed.length === 3 ? 'Fixed' : fixed.length ? `Fixed ${fixed.join(' ')}` : 'Free';
}

/** Feature-tree columns: "Plane" | "3487". */
export function cols(row: Row): { name: string; value: string } {
  switch (kindOf(row.label)) {
    case 'S': {
      const s = row as SurfaceRow;
      if (s.kind === 'cylinder' && s.radius) return { name: 'Cylinder', value: dia(s.radius) };
      return { name: surfaceName(s), value: num(s.area) };
    }
    case 'B': {
      const b = row as BodyRow;
      return { name: roleName(b), value: b.name };
    }
    case 'L': {
      const l = row as LoadRow;
      const m = l.moment ? Math.hypot(...l.moment) : 0;
      if (l.magnitude > 0 || !m) return { name: m ? 'Force + moment' : 'Force', value: `${num(l.magnitude)} ${axisDir(l.direction)}` };
      return { name: 'Moment', value: `${num(m)} ${axisDir(l.moment!)}` };
    }
    case 'F':
      return { name: fixText(row as SupportRow), value: '' };
    case 'R': {
      const r = row as RegionRow;
      if (r.kind === 'member') return { name: 'Member', value: `L ${num(r.length)}` };
      if (r.kind === 'plate') return { name: 'Plate', value: `${num(r.length)} × ${num(r.width ?? 0)}` };
      return { name: regionName(r), value: `t ${num(r.thickness_mean)}` };
    }
    default:
      return { name: '', value: '' };
  }
}

/** Tree icon and its colour class. */
export function iconFor(row: Row): { name: IconName; cls: string } {
  switch (kindOf(row.label)) {
    case 'S': {
      const k = (row as SurfaceRow).kind;
      return { name: k === 'cylinder' ? 'face-cyl' : k === 'plane' ? 'face-plane' : 'face-other', cls: 'k-S' };
    }
    case 'B': {
      const role = (row as BodyRow).role;
      if (role === 'design') return { name: 'part', cls: 'k-B' };
      if (role === 'keep_in') return { name: 'body-keepin', cls: 'keep-in' };
      if (role === 'keep_out') return { name: 'body-keepout', cls: 'keep-out' };
      return { name: 'body-ref', cls: 'k-B' };
    }
    case 'L':
      return { name: 'load', cls: 'k-L' };
    case 'F':
      return { name: 'support', cls: 'k-F' };
    default:
      const k = (row as RegionRow).kind;
      return { name: k === 'member' ? 'region-member' : k === 'plate' ? 'region-plate' : 'region-node', cls: 'k-R' };
  }
}

/** Tooltip and row title: "Plane · area 4087 · normal (0, 0, 1)". */
export function describe(row: Row): string {
  const on = (t: string[]) => (t.length ? [`on ${t.join(', ')}`] : []);
  switch (kindOf(row.label)) {
    case 'S': {
      const s = row as SurfaceRow;
      const parts = [surfaceName(s)];
      if (s.radius) parts.push(dia(s.radius));
      if (s.axis) parts.push(`axis ${vec(s.axis)}`);
      parts.push(`area ${num(s.area)}`);
      if (s.normal) parts.push(`normal ${vec(s.normal)}`);
      return parts.join(' · ');
    }
    case 'B': {
      const b = row as BodyRow;
      return `${roleName(b)} · ${b.name}`;
    }
    case 'L': {
      const l = row as LoadRow;
      const parts: string[] = [];
      if (l.magnitude > 0 || !l.moment) parts.push(`Force ${num(l.magnitude)}`, vec(l.direction));
      if (l.moment) parts.push(`Moment ${num(Math.hypot(...l.moment))} ${vec(l.moment)}`);
      if (l.point) parts.push(`at ${vec(l.point)}`);
      if (l.distribution) parts.push(l.distribution === 'bearing' ? 'pin bearing' : 'area (pressure)');
      if (l.n_loaded !== undefined && l.n_nodes !== undefined && l.n_loaded < l.n_nodes) parts.push(`${l.n_loaded} of ${l.n_nodes} nodes loaded`);
      const mc = l.moment_at_centroid;
      if (mc && l.point && Math.hypot(...mc) > 0) parts.push(`moment on the part ${vec(mc)}`);
      return [...parts, ...on(l.targets), ...(l.name ? [l.name] : [])].join(' · ');
    }
    case 'F': {
      const f = row as SupportRow;
      return [fixText(f), ...on(f.targets), ...(f.name ? [f.name] : [])].join(' · ');
    }
    case 'R': {
      const r = row as RegionRow;
      const parts = [regionName(r)];
      if (r.kind === 'member') parts.push(`L ${num(r.length)}`);
      if (r.kind === 'plate') parts.push(`${num(r.length)} × ${num(r.width ?? 0)}`);
      const p10 = r.thickness_p10 !== undefined ? `p10 ${num(r.thickness_p10)}, ` : '';
      parts.push(`${r.kind === 'plate' ? 'wall' : 't'} ${num(r.thickness_mean)} (${p10}min ${num(r.thickness_min)})`);
      if (r.kind === 'plate' && r.normal) parts.push(`normal ${vec(r.normal)}`);
      return parts.join(' · ');
    }
    default:
      return '';
  }
}
