// Number labels (S3, L1, R2, ...) drawn as HTML over the canvas. Every frame they are re-projected and decluttered:
// in priority order (selected, hovered, loads/supports, regions, surfaces by size, bodies) a label is placed only
// where it does not cover one already placed; hidden-side labels are dropped unless selected (then dimmed).
import { kindOf } from '../labels';
import type { Scene3D } from '../scene/Scene3D';

export interface LabelFilter {
  selected: ReadonlySet<string>;
  hovered: string | null;
  /** the 'Labels' toggle; selected / hovered labels show regardless */
  showAll: boolean;
  /** whether a label's entity is on screen at all (its layer is visible) */
  shown(label: string): boolean;
}

interface Slot {
  el: HTMLDivElement;
  w: number;
  h: number;
}

const PRIORITY: Record<string, number> = { L: 1, F: 1, R: 2, S: 3, B: 4 };
const PAD = 3;

export class LabelLayer {
  private readonly slots = new Map<string, Slot>();
  /** labels drawn in the last frame, for tests and the hover logic */
  visible = new Set<string>();

  constructor(
    private readonly root: HTMLElement,
    private readonly scene: Scene3D,
    private readonly onClick: (label: string, add: boolean) => void,
    private readonly onHover: (label: string | null, at: { x: number; y: number } | null) => void,
  ) {}

  private slot(label: string): Slot {
    let s = this.slots.get(label);
    if (s) return s;
    const el = document.createElement('div');
    el.className = `lbl k-${kindOf(label) ?? 'X'}`;
    el.textContent = label;
    el.dataset.label = label;
    el.addEventListener('click', (e) => {
      e.stopPropagation();
      this.onClick(label, e.shiftKey || e.metaKey || e.ctrlKey);
    });
    el.addEventListener('pointerenter', () => {
      const r = el.getBoundingClientRect();
      const v = this.root.getBoundingClientRect();
      this.onHover(label, { x: r.left - v.left, y: r.bottom - v.top - 10 });
    });
    el.addEventListener('pointerleave', () => this.onHover(null, null));
    this.root.appendChild(el);
    s = { el, w: 0, h: 0 };
    this.slots.set(label, s);
    return s;
  }

  /** Drop labels whose entity no longer exists (after a reload). */
  sync(labels: Iterable<string>): void {
    const keep = new Set(labels);
    for (const [label, s] of this.slots) {
      if (!keep.has(label)) {
        s.el.remove();
        this.slots.delete(label);
      }
    }
    for (const l of keep) this.slot(l);
  }

  update(f: LabelFilter): void {
    const w = this.root.clientWidth;
    const h = this.root.clientHeight;
    const cands: { label: string; x: number; y: number; prio: number; forced: boolean; dim: boolean }[] = [];
    let order = 0;
    for (const a of this.scene.anchors.values()) {
      order++;
      const s = this.slots.get(a.label);
      if (!s) continue;
      const k = kindOf(a.label) ?? 'B';
      // loads and supports are few and matter most: always labelled (dimmed when behind the part)
      const forced = f.selected.has(a.label) || f.hovered === a.label || ((k === 'L' || k === 'F') && f.showAll);
      let ok = f.shown(a.label) && (f.showAll || forced);
      // B1 (the whole part) is labelled only on demand
      if (a.label === 'B1' && !forced) ok = false;
      const occ = this.scene.isOccluded(a.label);
      if (occ && !forced) ok = false;
      const p = ok ? this.scene.project(a.pos) : null;
      if (!p || !p.front || p.x < -20 || p.y < -20 || p.x > w + 20 || p.y > h + 20) {
        s.el.style.display = 'none';
        continue;
      }
      // S numbers rank by area (S1 largest), so the anchor order already prefers big surfaces
      cands.push({ label: a.label, x: p.x, y: p.y, prio: forced ? 0 : PRIORITY[k]! * 10000 + order, forced, dim: occ });
    }
    cands.sort((a, b) => a.prio - b.prio);
    const placed: [number, number, number, number][] = [];
    const next = new Set<string>();
    for (const c of cands) {
      const s = this.slots.get(c.label)!;
      if (!s.w) {
        s.el.style.display = '';
        s.w = s.el.offsetWidth || 8 + 7 * c.label.length;
        s.h = s.el.offsetHeight || 16;
      }
      const x0 = c.x - s.w / 2;
      const y0 = c.y - s.h / 2;
      const box: [number, number, number, number] = [x0 - PAD, y0 - PAD, x0 + s.w + PAD, y0 + s.h + PAD];
      const hit = placed.some((b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1]);
      if (hit && !c.forced) {
        s.el.style.display = 'none';
        continue;
      }
      placed.push(box);
      next.add(c.label);
      s.el.style.display = '';
      s.el.style.transform = `translate(${Math.round(x0)}px, ${Math.round(y0)}px)`;
      s.el.classList.toggle('sel', f.selected.has(c.label));
      s.el.classList.toggle('hov', f.hovered === c.label);
      s.el.classList.toggle('dim', c.dim);
    }
    this.visible = next;
  }

  /** Client-space centre of a drawn label (tests click on it). */
  centre(label: string): { x: number; y: number } | null {
    const s = this.slots.get(label);
    if (!s || s.el.style.display === 'none') return null;
    const r = s.el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }
}
