// One-line descriptions of the numbered entities (hover tooltip, entity list, the context pushed to the AI).
import { kindOf, num, vec } from '../labels';
import type { BodyRow, Entities, LoadRow, RegionRow, SupportRow, SurfaceRow } from '../types';

export type Row = SurfaceRow | BodyRow | LoadRow | SupportRow | RegionRow;

export function indexEntities(e: Entities): Map<string, Row> {
  const m = new Map<string, Row>();
  for (const r of [...e.surfaces, ...e.bodies, ...e.loads, ...e.supports, ...e.regions]) m.set(r.label, r);
  return m;
}

const AXES = ['x', 'y', 'z'];
const ROLE: Record<string, string> = { design: 'design part', keep_in: 'keep-in zone', keep_out: 'keep-out zone' };

/** Short text for list rows: "plane · 3487". */
export function brief(row: Row): string {
  switch (kindOf(row.label)) {
    case 'S': {
      const s = row as SurfaceRow;
      return s.kind === 'cylinder' && s.radius ? `cylinder r ${num(s.radius)}` : `${s.kind} · ${num(s.area)}`;
    }
    case 'B': {
      const b = row as BodyRow;
      return ROLE[b.role] ?? b.role;
    }
    case 'L': {
      const l = row as LoadRow;
      return `${num(l.magnitude)} ${vec(l.direction)}`;
    }
    case 'F': {
      const f = row as SupportRow;
      const fixed = AXES.filter((_, i) => f.fix[i]);
      return fixed.length === 3 ? 'fixed' : fixed.length ? `fixed ${fixed.join('')}` : 'free';
    }
    case 'R': {
      const r = row as RegionRow;
      return `${r.kind} · ${num(r.length)}`;
    }
    default:
      return '';
  }
}

/** Full sentence for the tooltip and the AI context. */
export function describe(row: Row): string {
  const on = (t: string[]) => (t.length ? ` on ${t.join(', ')}` : '');
  switch (kindOf(row.label)) {
    case 'S': {
      const s = row as SurfaceRow;
      const parts = [`${s.kind} surface`, `area ${num(s.area)}`];
      if (s.normal) parts.push(`normal ${vec(s.normal)}`);
      if (s.radius) parts.push(`radius ${num(s.radius)}`);
      if (s.axis) parts.push(`axis ${vec(s.axis)}`);
      return parts.join(', ');
    }
    case 'B': {
      const b = row as BodyRow;
      return `${ROLE[b.role] ?? b.role}: ${b.name}`;
    }
    case 'L': {
      const l = row as LoadRow;
      return `load ${num(l.magnitude)} along ${vec(l.direction)}${on(l.targets)}${l.name ? ` (${l.name})` : ''}`;
    }
    case 'F': {
      const f = row as SupportRow;
      const fixed = AXES.filter((_, i) => f.fix[i]);
      return `support, fixed ${fixed.length ? fixed.join(' ') : 'nothing'}${on(f.targets)}${f.name ? ` (${f.name})` : ''}`;
    }
    case 'R': {
      const r = row as RegionRow;
      return `${r.kind}, length ${num(r.length)}, thickness ${num(r.thickness_mean)} (min ${num(r.thickness_min)})`;
    }
    default:
      return '';
  }
}
