// Reference tags (S3, L1, R2, ...) drawn as HTML over the canvas, each on a short leader line ending in an anchor
// dot on its entity (the CAD balloon idiom: the tag never covers its own anchor point). Every frame they are
// re-projected and decluttered: in priority order (selected, hovered, loads/supports, regions, surfaces by size,
// bodies) a tag takes the first of four diagonal spots (its previous one first) that hits no tag or dot already
// placed. Only the largest result regions get a tag unless picked. Hidden-side tags are dropped unless forced
// (then drawn with a dashed leader and a hollow dot).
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
  g: SVGGElement;
  line: SVGLineElement;
  dot: SVGCircleElement;
  w: number;
  h: number;
  /** index into DIRS of the last placement, tried first next frame */
  dir: number;
}

type Box = [number, number, number, number];

const SVG_NS = 'http://www.w3.org/2000/svg';
const PRIORITY: Record<string, number> = { L: 1, F: 1, R: 2, S: 3, B: 4 };
const PAD = 4;
const GAP = 10;
const DOT = 4;
const MARGIN = 2;
/** R tags shown without being picked or hovered (R1 is the longest member) */
const MAX_REGION_TAGS = 5;
/** S tags shown without being picked or hovered: the largest (a scanned mesh has hundreds of tiny ones) */
const MAX_SURFACE_TAGS = 30;
/** NE, NW, SE, SW */
const DIRS: readonly [number, number][] = [
  [1, -1],
  [-1, -1],
  [1, 1],
  [-1, 1],
];

const crisp = (v: number) => Math.round(v) + 0.5;
const hits = (a: Box, b: Box) => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];

export class LabelLayer {
  private readonly slots = new Map<string, Slot>();
  private readonly leaders: SVGSVGElement;
  /** labels drawn in the last frame, for tests and the hover logic */
  visible = new Set<string>();

  constructor(
    private readonly root: HTMLElement,
    private readonly scene: Scene3D,
    private readonly onClick: (label: string, add: boolean) => void,
    private readonly onHover: (label: string | null, at: { x: number; y: number } | null) => void,
  ) {
    this.leaders = document.createElementNS(SVG_NS, 'svg');
    this.leaders.setAttribute('class', 'leaders');
    this.leaders.setAttribute('aria-hidden', 'true');
    root.prepend(this.leaders);
  }

  private slot(label: string): Slot {
    let s = this.slots.get(label);
    if (s) return s;
    const k = kindOf(label) ?? 'X';
    const el = document.createElement('div');
    el.className = `lbl k-${k}`;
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
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('class', `ld k-${k}`);
    g.dataset.label = label;
    const line = document.createElementNS(SVG_NS, 'line');
    const dot = document.createElementNS(SVG_NS, 'circle');
    dot.setAttribute('r', '2');
    g.append(line, dot);
    this.leaders.append(g);
    s = { el, g, line, dot, w: 0, h: 0, dir: 0 };
    this.slots.set(label, s);
    return s;
  }

  private hide(s: Slot): void {
    s.el.style.display = 'none';
    s.g.style.display = 'none';
  }

  /** Drop labels whose entity no longer exists (after a reload); `variant` adds a class (B#: keep-in / keep-out). */
  sync(labels: Iterable<string>, variant: (label: string) => string = () => ''): void {
    const keep = new Set(labels);
    for (const [label, s] of this.slots) {
      if (!keep.has(label)) {
        s.el.remove();
        s.g.remove();
        this.slots.delete(label);
      }
    }
    for (const l of keep) {
      const s = this.slot(l);
      const v = variant(l);
      for (const e of [s.el, s.g]) {
        e.classList.remove('keep-in', 'keep-out');
        if (v) e.classList.add(v);
      }
    }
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
      // loads and supports are few and matter most: always labelled (dashed leader when behind the part)
      const forced = f.selected.has(a.label) || f.hovered === a.label || ((k === 'L' || k === 'F') && f.showAll);
      let ok = f.shown(a.label) && (f.showAll || forced);
      // B1 (the whole part) is labelled only on demand
      if (a.label === 'B1' && !forced) ok = false;
      const occ = this.scene.isOccluded(a.label);
      if (occ && !forced) ok = false;
      const p = ok ? this.scene.project(a.pos) : null;
      if (!p || !p.front || p.x < -20 || p.y < -20 || p.x > w + 20 || p.y > h + 20) {
        this.hide(s);
        continue;
      }
      // S numbers rank by area (S1 largest), so the anchor order already prefers big surfaces
      cands.push({ label: a.label, x: p.x, y: p.y, prio: forced ? 0 : PRIORITY[k]! * 10000 + order, forced, dim: occ });
    }
    cands.sort((a, b) => a.prio - b.prio);
    const placed: Box[] = [];
    const next = new Set<string>();
    let regions = 0;
    let surfaces = 0;
    const inView = (b: Box) => b[0] >= MARGIN && b[1] >= MARGIN && b[2] <= w - MARGIN && b[3] <= h - MARGIN;
    for (const c of cands) {
      const s = this.slots.get(c.label)!;
      if (!c.forced && ((kindOf(c.label) === 'R' && regions >= MAX_REGION_TAGS) || (kindOf(c.label) === 'S' && surfaces >= MAX_SURFACE_TAGS))) {
        this.hide(s);
        continue;
      }
      if (!s.w) {
        s.el.style.display = '';
        s.w = s.el.offsetWidth || 8 + 7 * c.label.length;
        s.h = s.el.offsetHeight || 16;
      }
      const boxAt = (d: number): Box => {
        const [sx, sy] = DIRS[d]!;
        const x0 = sx > 0 ? c.x + GAP : c.x - GAP - s.w;
        const y0 = sy < 0 ? c.y - GAP - s.h : c.y + GAP;
        return [x0, y0, x0 + s.w, y0 + s.h];
      };
      const dot: Box = [c.x - DOT, c.y - DOT, c.x + DOT, c.y + DOT];
      const order = [s.dir, ...DIRS.keys()].filter((d, i, all) => all.indexOf(d) === i);
      let dir = -1;
      for (const d of order) {
        const b = boxAt(d);
        const padded: Box = [b[0] - PAD, b[1] - PAD, b[2] + PAD, b[3] + PAD];
        if (inView(b) && !placed.some((p) => hits(padded, p)) && !hits(b, dot)) {
          dir = d;
          break;
        }
      }
      if (dir < 0) {
        if (!c.forced) {
          this.hide(s);
          continue;
        }
        dir = order.find((d) => inView(boxAt(d))) ?? 0;
      }
      s.dir = dir;
      let [x0, y0] = boxAt(dir);
      if (!inView(boxAt(dir))) {
        // forced and nowhere fits: clamp into the view
        x0 = Math.min(Math.max(MARGIN, x0), w - MARGIN - s.w);
        y0 = Math.min(Math.max(MARGIN, y0), h - MARGIN - s.h);
      }
      const box: Box = [x0, y0, x0 + s.w, y0 + s.h];
      placed.push(box, dot);
      next.add(c.label);
      if (kindOf(c.label) === 'R') regions++;
      else if (kindOf(c.label) === 'S' && !c.forced) surfaces++;
      const [sx, sy] = DIRS[dir]!;
      s.el.style.display = '';
      s.el.style.transform = `translate(${Math.round(x0)}px, ${Math.round(y0)}px)`;
      s.g.style.display = '';
      const ax = crisp(c.x);
      const ay = crisp(c.y);
      s.line.setAttribute('x1', String(ax));
      s.line.setAttribute('y1', String(ay));
      s.line.setAttribute('x2', String(crisp(sx > 0 ? x0 : x0 + s.w - 1)));
      s.line.setAttribute('y2', String(crisp(sy < 0 ? y0 + s.h - 1 : y0)));
      s.dot.setAttribute('cx', String(ax));
      s.dot.setAttribute('cy', String(ay));
      const sel = f.selected.has(c.label);
      const hov = f.hovered === c.label;
      for (const e of [s.el, s.g]) {
        e.classList.toggle('sel', sel);
        e.classList.toggle('hov', hov);
        e.classList.toggle('dim', c.dim);
      }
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
